"""The window: PySide6, same visual identity as the Linux GTK window.

Same thesis as the GTK build (see stillpoint/ui.py): one big indication of how close the
computer is to choking, a thin honest memory line, and apps as rows with one main action
each. One accent colour (amber), coral only for pressure. Kept on purpose:
dark warm neutral #131519, amber #DB8C0F, coral warn #F57366, the Inter typeface, three tabs
(Now / Apps / System), a ring gauge (track ring, breathing halo, big number, state line,
legend), app rows, toasts, a footer, and an "Open at login" switch.

What is Windows-specific: the panel colour is read from the current Windows theme (dark mode
gets a dark panel, light mode a light one — an app that hard-codes dark looks wrong in the task
bar and in dialogs), and the numbers say "estimated" because Windows has no PSI.

PySide6 is imported lazily so this module imports on Linux without it (tests, lint).
Strings live in STRINGS_EN for review: sentence case, no ALL CAPS, no emoji.
"""
from __future__ import annotations

import html
import json
import logging
import math
import os
import sys
import time
import urllib.request
from dataclasses import dataclass

from . import collector_win as cw
from . import director_win, theme_win
from .collector_win import Snapshot
from .director_win import Director, Regras
from .manager_win import ActionResult, Manager
from .platform_check import is_windows

log = logging.getLogger(__name__)

STRINGS_EN: dict[str, str] = {
    "title": "Stillpoint",
    "brand_sub": "Your computer, breathing",
    "tab_now": "Now",
    "tab_apps": "Apps",
    "tab_system": "System",
    "undo": "Undo",
    "hide": "Hide",
    "gauge_caption": "Estimated pressure, %",
    "gauge_state_calm": "No snag",
    "gauge_state_light": "light",
    "gauge_state_attention": "attention",
    "gauge_state_choking": "choking",
    "gauge_legend": "{avail} available of {total}",
    "frontmost": "In front: {label}",
    "nobody_frontmost": "No app is in front",
    "auto_on": "Watching the app in front and heavy background apps",
    "free_now": "Free memory now",
    "take_care": "Take care automatically",
    "open_at_login": "Open at login",
    "footer": "Updated at {time}, measuring {ms} ms per cycle \u00b7 Stillpoint uses {mb} MB",
    "footer_failed": "Measurement failed: {error}",
    "row_processes": "{n} processes",
    "row_manageable": "manageable",
    "row_system": "part of Windows",
    "row_braked": "Braked",
    "row_protected": "Protected",
    "row_paused": "Paused",
    "pill_automatic": "automatic",
    "pill_manual": "you are in control",
    "action_brake": "Brake",
    "action_release": "Release",
    "action_resume": "Resume",
    "action_unprotect": "Unprotect",
    "action_unavailable": "Windows process",
    "apps_filter": "Find a program",
    "empty_apps": "Nothing heavy enough to show right now.",
    "memory_title": "Memory",
    "memory_line_available": "Available now",
    "memory_line_used": "In use by apps",
    "memory_line_total": "Total",
    "memory_line_pressure": "Estimated pressure",
    "swap_title": "Page file",
    "swap_line_used": "In use",
    "swap_line_commit": "Committed",
    "swap_note": "Windows moves pages you are not touching to the page file. That is normal; "
                 "an almost full page file is not.",
    "unknown": "unknown",
    "what_title": "What Stillpoint did",
    "toast_protect": "Protecting {label} (best effort: priority and never trimmed).",
    "toast_brake": "Braking {label}: lower priority, nothing closed.",
    "toast_release": "Released {label}.",
    "toast_pause": "Paused {label}.",
    "toast_freed": "Freed memory",
    "toast_undone": "Undone",
    "toast_auto_on": "Automatic care is on. It protects the app in front, brakes what is heavy "
                     "behind and releases it when the pressure passes.",
    "toast_auto_off": "Automatic care is off and everything it changed has been restored.",
    "toast_nothing_to_free": "There is no background app big enough to free memory from.",
    "toast_login_on": "Stillpoint will open with Windows.",
    "toast_login_off": "Stillpoint will no longer open with Windows.",
    "toast_login_failed": "Windows did not accept the change (the registry refused it).",
    "toast_measure_failed": "Could not read the system information this time. Trying again shortly.",
    "sentence_calm": "Everything is breathing.",
    "sentence_tight": "The memory is getting tight.",
    "sentence_choking": "The system is struggling for memory.",
    "sentence_auto": "Automatic care is on: what it does appears here as it happens.",
    "close_hint": "Closing the window keeps Stillpoint in the system tray.",
}

FONT_FAMILY = "Stillpoint Inter"
FALLBACK_FAMILIES = "Segoe UI, 'Segoe UI Variable', Tahoma, sans-serif"
INTER_URL = ("https://github.com/rsms/inter/releases/download/v4.1/Inter-4.1.zip")


# ───────────────────────────── text helpers ─────────────────────────────

def fmt_mb(mb: float) -> str:
    """Windows-style sizes: MB below 1 GB, one decimal of GB above (no fake precision)."""
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:.0f} MB"


# Kept under the Linux name so a reader can map the two files.
mb = fmt_mb


def state_key(pressure: float) -> str:
    """Same four bands as the GTK gauge, same thresholds (> run in the middle)."""
    if pressure < 5:
        return "calm"
    if pressure < 15:
        return "light"
    if pressure < 35:
        return "attention"
    return "choking"


def row_button(state: dict) -> tuple[str, str]:
    """(label, action) for the single action button of a row.

    One button per row, like the Linux window: the next sensible step. Release/Resume win
    over anything else because putting an app back to normal must always be one click away.
    """
    if state.get("frozen"):
        return STRINGS_EN["action_resume"], "resume"
    if state.get("brake") or state.get("throttle_only"):
        return STRINGS_EN["action_release"], "release"
    if state.get("protected"):
        return STRINGS_EN["action_unprotect"], "unprotect"
    # safe list, self, or nothing measurable: `can_touch` is set by the window per row
    if not state.get("can_touch", not state.get("safe")):
        return STRINGS_EN["action_unavailable"], "none"
    return STRINGS_EN["action_brake"], "brake"


@dataclass
class Pending:
    """An action in flight and the cycle it started in. As the Linux window does with
    `_assinatura`, the refresh after an action is skipped when a newer cycle already drew
    fresher state, so a slow answer cannot paint over it."""
    seq: int
    name: str


# ───────────────────────────── fonts ─────────────────────────────

def font_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Stillpoint", "fonts")


def _bundled_inter() -> str | None:
    """The Linux package ships Inter (SIL OFL). Reuse it if it is next to us; never copy
    a font we cannot see the licence for — hence the file is only used in place."""
    here = os.path.dirname(os.path.abspath(__file__))
    pkg = os.path.dirname(os.path.dirname(here))
    cand = os.path.join(pkg, "data", "fonts", "Inter-Regular.ttf")
    return cand if os.path.exists(cand) else None


class Fonts:
    """Inter, loaded from an existing copy or downloaded once, never bundled by us.

    Fallback chain is ordered: Stillpoint Inter -> Inter (installed) -> Segoe UI (Windows UI font).
    """

    def __init__(self, app, download: bool = True) -> None:
        self.app = app
        self.family = "Segoe UI"
        self.source = "fallback"
        path = _bundled_inter()
        if path:
            self._add(path)
        else:
            cached = self._cached()
            if cached:
                self._add(cached)
            elif download and is_windows():
                try:
                    self._download()
                except Exception as e:        # network is optional: the UI must still open
                    log.info("Inter download skipped: %s", e)

    def _add(self, path: str) -> None:
        from PySide6.QtGui import QFontDatabase
        fid = QFontDatabase.addApplicationFont(path)
        if fid >= 0 and QFontDatabase.applicationFontFamilies(fid):
            self.family = QFontDatabase.applicationFontFamilies(fid)[0]
            self.source = "inter"

    def _cached(self) -> str | None:
        p = os.path.join(font_dir(), "Inter-Regular.ttf")
        return p if os.path.exists(p) else None

    def _download(self) -> None:
        dest = font_dir()
        os.makedirs(dest, exist_ok=True)
        import io
        import zipfile
        with urllib.request.urlopen(INTER_URL, timeout=20) as r:
            data = r.read(30 * 1024 * 1024)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                base = os.path.basename(name)
                if base in ("Inter-Regular.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf") and "extras/ttf" in name:
                    with open(os.path.join(dest, base), "wb") as f:
                        f.write(z.read(name))
        path = self._cached()
        if path:
            self._add(path)


# ───────────────────────────── widgets ─────────────────────────────

def _qt():
    """Lazy import: this module must import on a machine without PySide6."""
    from PySide6 import QtCore, QtGui, QtWidgets
    return QtCore, QtGui, QtWidgets


def build_stylesheet(p: theme_win.Palette, families: str) -> str:
    return f"""
QWidget {{ background: {p.bg}; color: {p.text}; font-family: {families}; font-size: 13px; }}
QMainWindow, QWidget#root {{ background: {p.bg}; }}
QLabel#brand {{ font-size: 15px; font-weight: 700; }}
QLabel#brandSub, QLabel#small, QLabel#meta {{ font-size: 11px; color: {p.text_dim}; }}
QLabel#h2 {{ font-size: 15px; font-weight: 600; }}
QLabel#body {{ font-size: 13px; color: {p.text_muted}; }}
QLabel#num {{ font-size: 15px; font-weight: 700; }}
QPushButton {{ background: {p.surface_raised}; border: 1px solid {p.border}; border-radius: 10px;
               padding: 7px 13px; min-height: 22px; font-weight: 600; }}
QPushButton:hover {{ background: {p.border}; }}
QPushButton:focus {{ border: 1px solid {p.accent}; }}
QPushButton:disabled {{ color: {p.text_dim}; }}
QPushButton#primary {{ background: {p.accent}; color: #1A1206; border: none; }}
QPushButton#primary:hover {{ background: {p.accent_hover}; }}
QPushButton#ghost {{ background: transparent; border: none; color: {p.text_muted}; }}
QPushButton#ghost:hover {{ background: {p.surface_raised}; color: {p.text}; }}
QPushButton#tab {{ background: transparent; border: none; border-bottom: 2px solid transparent;
                   border-radius: 0; color: {p.text_dim}; padding: 8px 2px; }}
QPushButton#tab[active="true"] {{ color: {p.accent}; border-bottom: 2px solid {p.accent}; }}
QFrame#card {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; }}
QFrame#approw {{ border-radius: 12px; }}
QFrame#approw:hover {{ background: {p.surface_raised}; }}
QLabel#pill {{ font-size: 10.5px; font-weight: 600; border-radius: 9px; padding: 2px 8px;
               background: {p.surface_raised}; border: 1px solid {p.border}; color: {p.text_muted}; }}
QLabel#pill[state="ok"] {{ color: {p.accent}; border: 1px solid {p.accent_border}; background: {p.accent_soft}; }}
QLabel#pill[state="warn"] {{ color: {p.warn}; border: 1px solid {p.warn_border}; background: {p.warn_soft}; }}
QLabel#pill[state="frozen"] {{ color: {p.info}; border: 1px solid {p.info_border}; background: {p.info_soft}; }}
QLineEdit {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; padding: 7px 10px; }}
QLineEdit:focus {{ border: 1px solid {p.accent}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 34px; height: 18px; border-radius: 9px; background: {p.surface_raised};
                        border: 1px solid {p.border}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border: 1px solid {p.accent}; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 4px; min-height: 24px; }}
QFrame#toast {{ border-radius: 12px; background: {p.surface_raised}; border: 1px solid {p.border};
                border-left: 3px solid {p.accent}; }}
QFrame#toast[kind="warn"] {{ border-left: 3px solid {p.warn}; }}
"""


class Gauge:
    """Ring gauge drawn with QPainter: track ring, breathing halo, amber fill arc, round tip,
    big centred number, small state line under it, legend under the ring (as the GTK one)."""

    def __init__(self, parent=None) -> None:
        QtCore, QtGui, QtWidgets = _qt()
        self.value = 0.0
        self.avail_mb = 0.0
        self.total_mb = 0.0
        self.pulse = 0.0
        self._t = 0
        self.widget = _GaugeWidget(self)
        QtCore.QTimer(self.widget, timeout=self._animate, interval=80).start()
        self.widget.setMinimumSize(240, 250)
        self.widget.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def _animate(self) -> None:
        self._t += 1
        self.pulse = 0.5 + 0.5 * math.sin(self._t * 0.08)     # ~3.2 s breathing cycle
        self.widget.update()

    def paint(self, w, h: int, p: theme_win.Palette) -> None:
        QtCore, QtGui, QtWidgets = _qt()
        painter = QtGui.QPainter(self.widget)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.TextAntialiasing)
        v = max(0.0, min(100.0, self.value))
        rgb = p.pressure(v)                          # (r, g, b) floats, 0..1
        color = theme_win.qcolor(rgb)
        cx, cy = w / 2, (h - 18) / 2
        r = min(w, h - 18) / 2 - 28

        pen = QtGui.QPen(theme_win.qcolor(p.border), 14, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
        painter.setPen(pen)
        painter.drawEllipse(QtCore.QPointF(cx, cy), r, r)

        frac = v / 100.0
        if v > 3:                                   # halo: only when there is pressure
            halo = QtGui.QColor(color)                  # copy: only the halo gets alpha
            halo.setAlphaF(0.07 + 0.10 * self.pulse * min(1.0, v / 40))
            painter.setPen(QtGui.QPen(halo, 22, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
            painter.drawEllipse(QtCore.QPointF(cx, cy), r - 2, r - 2)
        if frac > 0.002:
            painter.setPen(QtGui.QPen(color, 14, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            # starts at 12 o'clock (-90 degrees, Qt counts in 1/16th) and sweeps clockwise
            painter.drawArc(QtCore.QRectF(cx - r, cy - r, 2 * r, 2 * r), -90 * 16, int(-360 * 16 * frac))
            ang = math.radians(-90 + 360 * frac)
            painter.setBrush(color)
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawEllipse(QtCore.QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)), 7, 7)

        family = self.widget.font().family()
        def text(txt, size, color_, weight, y, alpha=None):
            f = QtGui.QFont(family, int(size))
            f.setWeight(weight)
            painter.setFont(f)
            c = theme_win.qcolor(color_)
            if alpha is not None:
                c.setAlphaF(alpha)
            painter.setPen(c)
            painter.drawText(QtCore.QRectF(0, y, w, size * 1.6), QtCore.Qt.AlignHCenter | QtCore.Qt.AlignVCenter, txt)

        state = STRINGS_EN["gauge_state_" + state_key(v)]
        text(STRINGS_EN["gauge_caption"], 10, p.text_dim, QtGui.QFont.Normal, cy - 62)
        text(f"{v:.0f}", 46, p.text, QtGui.QFont.Bold, cy - 42)
        text(state, 12, color, QtGui.QFont.Medium, cy + 18)
        text(STRINGS_EN["gauge_legend"].format(avail=fmt_mb(self.avail_mb), total=fmt_mb(self.total_mb)),
             11, p.text_muted, QtGui.QFont.Normal, cy + r + 8)
        painter.end()


class _GaugeWidget:
    """Created per instance: PySide6 widgets cannot be built before the QApplication."""

    def __new__(cls, gauge: Gauge):
        QtCore, QtGui, QtWidgets = _qt()

        class _W(QtWidgets.QWidget):
            def paintEvent(self, _event) -> None:
                gauge.paint(self.width(), self.height(), theme_win.palette())
        return _W()


class AppRow:
    """One row: name, state pill, working set, the single action button, a thin share bar."""

    def __new__(cls, app, max_mb: float, on_action, p: theme_win.Palette):
        QtCore, QtGui, QtWidgets = _qt()
        state = app.applied
        row = QtWidgets.QFrame()
        row.setObjectName("approw")
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(10, 8, 10, 8)
        name = QtWidgets.QLabel(app.label)
        name.setStyleSheet("font-weight: 600; font-size: 13.5px;")
        pill = QtWidgets.QLabel()
        pill.setObjectName("pill")
        key = "frozen" if state.get("frozen") else "warn" if state.get("brake") else "ok" if state.get("protected") else ""
        pill_text = {"frozen": STRINGS_EN["row_paused"], "warn": STRINGS_EN["row_braked"],
                     "ok": STRINGS_EN["row_protected"]}.get(key, "")
        pill.setText(pill_text)
        pill.setProperty("state", key)
        pill.setVisible(bool(pill_text))
        use = QtWidgets.QLabel(fmt_mb(app.mb))
        use.setObjectName("num")
        use.setMinimumWidth(64)
        use.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        label, action = row_button(state)
        btn = QtWidgets.QPushButton(label)
        btn.setEnabled(action != "none")
        btn.clicked.connect(lambda: on_action(app))
        lay.addWidget(name, 1)
        lay.addWidget(pill)
        lay.addWidget(use)
        lay.addWidget(btn)
        meta = STRINGS_EN["row_system"] if state.get("safe") else (
            STRINGS_EN["row_manageable"])
        if len(app.pids) > 1:
            meta = STRINGS_EN["row_processes"].format(n=len(app.pids)) + " \u00b7 " + meta
        row.setToolTip(meta)
        return row


class Window:
    """Main window. Built lazily through `__new__` so PySide6 is only needed at runtime."""

    def __new__(cls, director: Director, manager: Manager, controller=None, hidden: bool = False,
                snap_fn=None, feed=None):
        QtCore, QtGui, QtWidgets = _qt()
        p = theme_win.palette()

        class _Window(QtWidgets.QMainWindow):
            def __init__(self) -> None:
                super().__init__()
                self.setWindowTitle(STRINGS_EN["title"])
                self.resize(680, 640)
                self.manager = manager
                self.director = director
                self.controller = controller
                self.feed = feed
                self.auto = bool(controller and controller.auto)
                self.last: Snapshot | None = None
                self._seq = 0
                self._pending: Pending | None = None
                self._toasts: list = []
                self._signature = None
                self._snap_fn = snap_fn or (lambda: cw.read_snapshot(manager.api, manager))
                self.fonts = Fonts(QtWidgets.QApplication.instance())
                families = f"'{self.fonts.family}', {FALLBACK_FAMILIES}"
                self.setStyleSheet(build_stylesheet(p, families))
                self.setWindowIcon(_pulse_icon(p, "calm"))

                root = QtWidgets.QWidget()
                root.setObjectName("root")
                self.setCentralWidget(root)
                outer = QtWidgets.QVBoxLayout(root)
                outer.setContentsMargins(0, 0, 0, 0)
                outer.setSpacing(0)
                self.stack = QtWidgets.QStackedWidget()
                outer.addWidget(self._header())
                self.stack.addWidget(self._page_now())
                self.stack.addWidget(self._page_apps())
                self.stack.addWidget(self._page_system())
                outer.addWidget(self.stack, 1)
                outer.addWidget(self._footer())

                self._results: "queue.Queue" = __import__("queue").Queue()
                self.timer = QtCore.QTimer(self, interval=2000, timeout=self.refresh)
                self.timer.start()
                self._poll = QtCore.QTimer(self, interval=100, timeout=self._poll_results)
                self._poll.start()
                QtCore.QTimer.singleShot(0, self.refresh)
                self.closing = False
                if hidden:
                    self.hide()

            # ── header ──
            def _header(self):
                head = QtWidgets.QWidget()
                v = QtWidgets.QVBoxLayout(head)
                v.setContentsMargins(18, 16, 18, 0)
                v.setSpacing(2)
                top = QtWidgets.QHBoxLayout()
                brand = QtWidgets.QLabel(STRINGS_EN["title"])
                brand.setObjectName("brand")
                sub = QtWidgets.QLabel(STRINGS_EN["brand_sub"])
                sub.setObjectName("brandSub")
                names = QtWidgets.QVBoxLayout()
                names.setSpacing(0)
                names.addWidget(brand)
                names.addWidget(sub)
                top.addLayout(names, 1)
                undo = QtWidgets.QPushButton(STRINGS_EN["undo"])
                undo.clicked.connect(self._undo)
                hide = QtWidgets.QPushButton(STRINGS_EN["hide"])
                hide.setObjectName("ghost")
                hide.setToolTip(STRINGS_EN["close_hint"])
                hide.clicked.connect(self.hide)
                top.addWidget(undo)
                top.addWidget(hide)
                v.addLayout(top)
                tabs = QtWidgets.QHBoxLayout()
                tabs.setSpacing(22)
                self.tabs = []
                for key in ("tab_now", "tab_apps", "tab_system"):
                    b = QtWidgets.QPushButton(STRINGS_EN[key])
                    b.setObjectName("tab")
                    b.clicked.connect(lambda _=False, i=len(self.tabs): self._set_tab(i))
                    tabs.addWidget(b)
                    self.tabs.append(b)
                tabs.addStretch(1)
                v.addLayout(tabs)
                self._set_tab(0)
                return head

            def _set_tab(self, i: int) -> None:
                self.stack.setCurrentIndex(i)
                for j, b in enumerate(self.tabs):
                    b.setProperty("active", "true" if i == j else "false")
                    b.style().unpolish(b)
                    b.style().polish(b)
                if i == 2 and self.last:
                    self._fill_system(self.last)

            # ── Now ──
            def _page_now(self):
                page = QtWidgets.QWidget()
                lay = QtWidgets.QVBoxLayout(page)
                lay.setContentsMargins(20, 14, 20, 14)
                lay.setSpacing(12)
                self.gauge = Gauge()
                lay.addWidget(self.gauge.widget)
                self.sentence = QtWidgets.QLabel()
                self.sentence.setObjectName("h2")
                self.sentence.setWordWrap(True)
                self.explain = QtWidgets.QLabel()
                self.explain.setObjectName("body")
                self.explain.setWordWrap(True)
                lay.addWidget(self.sentence)
                lay.addWidget(self.explain)
                status = QtWidgets.QHBoxLayout()
                self.pill = QtWidgets.QLabel()
                self.pill.setObjectName("pill")
                self.status_text = QtWidgets.QLabel()
                self.status_text.setObjectName("small")
                status.addWidget(self.pill)
                status.addWidget(self.status_text, 1)
                lay.addLayout(status)
                self.did_label = QtWidgets.QLabel(STRINGS_EN["what_title"])
                self.did_label.setObjectName("small")
                self.did = QtWidgets.QLabel()
                self.did.setObjectName("body")
                self.did.setWordWrap(True)
                self.did_label.setVisible(False)
                self.did.setVisible(False)
                lay.addWidget(self.did_label)
                lay.addWidget(self.did)
                self.toast_box = QtWidgets.QVBoxLayout()
                self.toast_box.setSpacing(8)
                lay.addLayout(self.toast_box)
                lay.addStretch(1)
                actions = QtWidgets.QHBoxLayout()
                free = QtWidgets.QPushButton(STRINGS_EN["free_now"])
                free.setObjectName("primary")
                free.clicked.connect(self._free_now)
                self.auto_box = QtWidgets.QCheckBox(STRINGS_EN["take_care"])
                self.auto_box.setChecked(self.auto)
                self.auto_box.toggled.connect(self._toggle_auto)
                actions.addWidget(free)
                actions.addSpacing(12)
                actions.addWidget(self.auto_box)
                actions.addStretch(1)
                self.login_box = QtWidgets.QCheckBox(STRINGS_EN["open_at_login"])
                self.login_box.toggled.connect(self._toggle_login)
                self._sync_login()
                actions.addWidget(self.login_box)
                lay.addLayout(actions)
                return page

            # ── Apps ──
            def _page_apps(self):
                page = QtWidgets.QWidget()
                lay = QtWidgets.QVBoxLayout(page)
                lay.setContentsMargins(20, 14, 20, 14)
                self.filter = QtWidgets.QLineEdit()
                self.filter.setPlaceholderText(STRINGS_EN["apps_filter"])
                self.filter.textChanged.connect(lambda *_: self._fill_apps(self.last, force=True))
                lay.addWidget(self.filter)
                self.scroll = QtWidgets.QScrollArea()
                self.scroll.setWidgetResizable(True)
                self.rows_host = QtWidgets.QWidget()
                self.rows_lay = QtWidgets.QVBoxLayout(self.rows_host)
                self.rows_lay.setContentsMargins(0, 4, 0, 4)
                self.rows_lay.setSpacing(2)
                self.scroll.setWidget(self.rows_host)
                lay.addWidget(self.scroll, 1)
                return page

            # ── System ──
            def _page_system(self):
                page = QtWidgets.QWidget()
                self.sys_lay = QtWidgets.QVBoxLayout(page)
                self.sys_lay.setContentsMargins(20, 14, 20, 14)
                self.sys_lay.setSpacing(12)
                self.sys_lay.addStretch(1)
                return page

            def _card(self, title: str, lines: list[tuple[str, str]], note: str = ""):
                card = QtWidgets.QFrame()
                card.setObjectName("card")
                lay = QtWidgets.QVBoxLayout(card)
                lay.setContentsMargins(14, 12, 14, 12)
                t = QtWidgets.QLabel(title)
                t.setObjectName("small")
                lay.addWidget(t)
                for k, v in lines:
                    row = QtWidgets.QHBoxLayout()
                    kl = QtWidgets.QLabel(k)
                    kl.setObjectName("body")
                    vl = QtWidgets.QLabel(v)
                    vl.setObjectName("num")
                    vl.setAlignment(QtCore.Qt.AlignRight)
                    row.addWidget(kl)
                    row.addWidget(vl, 1)
                    lay.addLayout(row)
                if note:
                    n = QtWidgets.QLabel(note)
                    n.setObjectName("small")
                    n.setWordWrap(True)
                    lay.addWidget(n)
                return card

            def _fill_system(self, s: Snapshot) -> None:
                while self.sys_lay.count():
                    item = self.sys_lay.takeAt(0)
                    if item.widget():
                        item.widget().deleteLater()
                m = s.mem
                self.sys_lay.addWidget(self._card(STRINGS_EN["memory_title"], [
                    (STRINGS_EN["memory_line_available"], fmt_mb(m.available_kb)),
                    (STRINGS_EN["memory_line_used"], fmt_mb(m.used_kb)),
                    (STRINGS_EN["memory_line_total"], fmt_mb(m.total_kb)),
                    (STRINGS_EN["memory_line_pressure"],
                     f"{s.mem_psi.full_avg10:.0f} (estimated)"),
                ]))
                commit = m.commit_limit_bytes
                self.sys_lay.addWidget(self._card(STRINGS_EN["swap_title"], [
                    (STRINGS_EN["swap_line_used"], fmt_mb(m.swap_used_kb)),
                    (STRINGS_EN["swap_line_commit"],
                     f"{fmt_mb(m.commit_bytes / cw.MB)} of {fmt_mb(commit / cw.MB)}" if commit
                     else STRINGS_EN["unknown"]),
                ], STRINGS_EN["swap_note"]))
                self.sys_lay.addStretch(1)

            # ── footer ──
            def _footer(self):
                f = QtWidgets.QWidget()
                lay = QtWidgets.QHBoxLayout(f)
                lay.setContentsMargins(18, 8, 18, 10)
                self.status = QtWidgets.QLabel()
                self.status.setObjectName("small")
                self.cost = QtWidgets.QLabel()
                self.cost.setObjectName("small")
                lay.addWidget(self.status, 1)
                lay.addWidget(self.cost)
                return f

            # ── data ──
            def self_mb(self) -> float:
                try:
                    return self.manager.api.memory_info_pid(os.getpid())["working_set"] / cw.MB
                except Exception:
                    return 0.0

            def refresh(self) -> None:
                s = self._snap_fn() if self._snap_fn else None
                if s is None:
                    return
                self.last = s
                self._seq += 1
                self.gauge.value = s.mem_psi.full_avg10
                self.gauge.avail_mb = s.mem.available_kb
                self.gauge.total_mb = s.mem.total_kb
                self.gauge.widget.update()
                self._verdict(s)
                if self.auto:
                    for d in self.director.tick():          # decides on this same snapshot
                        self.toast(self._decision_text(d), "warn" if d.action == "brake" else "accent")
                self._status(s)
                self._did()
                self._fill_apps(s)
                if self.stack.currentIndex() == 2:
                    self._fill_system(s)
                self.status.setText(STRINGS_EN["footer"].format(
                    time=time.strftime("%H:%M:%S"), ms=s.scan_ms, mb=self.self_mb()))
                if self.controller is not None and hasattr(self.controller, "tray_update"):
                    self.controller.tray_update(s)

            @staticmethod
            def _decision_text(d) -> str:
                verb = {"protect": "toast_protect", "brake": "toast_brake", "release": "toast_release",
                        "pause": "toast_pause"}.get(d.action, "toast_protect")
                return STRINGS_EN[verb].format(label=d.app)

            def _verdict(self, s: Snapshot) -> None:
                v = s.mem_psi.full_avg10
                fg = next((a for a in s.apps if a.key and a.key == s.foreground_key), None)
                if v >= 35:
                    self.sentence.setText(STRINGS_EN["sentence_choking"])
                    big = max((a for a in s.apps if a.kind == "app" and a.mb >= 100),
                              key=lambda a: a.mb, default=None)
                    self.explain.setText(f"{big.label} is the heaviest at {fmt_mb(big.mb)}. "
                                         "Braking it lowers its priority; nothing is closed."
                                         if big else "Brake the heaviest app; nothing is closed.")
                elif v >= 15:
                    self.sentence.setText(STRINGS_EN["sentence_tight"])
                    self.explain.setText("Some programs are waiting for memory. Freeing memory trims "
                                         "background apps; the app in front is never touched.")
                else:
                    self.sentence.setText(STRINGS_EN["sentence_calm"])
                    self.explain.setText(STRINGS_EN["sentence_auto"] if self.auto else
                                         "No app is squeezing memory right now.")
                if fg is not None:
                    self.status_text.setText(STRINGS_EN["frontmost"].format(label=fg.label))
                else:
                    self.status_text.setText(STRINGS_EN["nobody_frontmost"])

            def _status(self, s: Snapshot) -> None:
                key = "ok" if self.auto else ""
                self.pill.setText(STRINGS_EN["pill_automatic"] if self.auto else STRINGS_EN["pill_manual"])
                self.pill.setProperty("state", key)
                self.pill.style().unpolish(self.pill)
                self.pill.style().polish(self.pill)

            def _did(self) -> None:
                items = director_win.recent(self.director)
                self.did_label.setVisible(bool(items))
                self.did.setVisible(bool(items))
                if items:
                    self.did.setText("\n".join(f"{html.escape(t)}" for t, _k in items[:5]))

            def _fill_apps(self, s: Snapshot | None, force: bool = False) -> None:
                if s is None:
                    return
                text = self.filter.text().strip().lower()
                apps = [a for a in s.apps if a.kind in ("app", "system") and a.root_pid != os.getpid()]
                apps = [a for a in apps if self.manager.settings.get(a.key, {}) or a.mb >= 20]
                apps.sort(key=lambda a: (not a.controllable, a.kind != "app", -a.mb))
                if text:
                    apps = [a for a in apps if text in a.label.lower()]
                apps = apps[:40]
                sig = [(a.key, round(a.mb), a.frozen, bool(self.manager.settings.get(a.key))) for a in apps]
                if sig == self._signature and not force:
                    return
                self._signature = sig
                while self.rows_lay.count():
                    item = self.rows_lay.takeAt(0)
                    if item.widget():
                        item.widget().deleteLater()
                if not apps:
                    empty = QtWidgets.QLabel(STRINGS_EN["empty_apps"])
                    empty.setObjectName("body")
                    self.rows_lay.addWidget(empty)
                max_mb = max((a.mb for a in apps), default=1.0)
                p = theme_win.palette()
                for a in apps:
                    self.rows_lay.addWidget(AppRow(a, max_mb, self._row_action, p))
                self.rows_lay.addStretch(1)

            # ── actions ──
            def _run(self, name: str, fn) -> None:
                """Actions run off the GUI thread (a scan can take 100+ ms), then report back
                through the queue so Qt objects are only touched on the GUI thread."""
                if self._pending is not None:
                    return
                pending = Pending(self._seq, name)
                self._pending = pending

                def work() -> None:
                    try:
                        result = fn()
                    except Exception as e:      # a surprise must not leave the row spinning
                        log.exception("action %s failed", name)
                        result = ActionResult(False, f"{name}: {e}")
                    self._results.put((pending, result))

                import threading
                threading.Thread(target=work, name=f"stillpoint-{name}", daemon=True).start()

            def _poll_results(self) -> None:
                while not self._results.empty():
                    pending, result = self._results.get()
                    if self._pending is pending:
                        self._pending = None
                        self._signature = None
                        if self._seq == pending.seq:
                            self.refresh()      # same cycle: repaint before announcing
                        self.toast(result.message, "accent" if result.ok else "warn")

            def _row_action(self, app) -> None:
                st = app.applied
                if st.get("frozen"):
                    self._run("resume", lambda: self.manager.resume(app))
                elif st.get("brake"):
                    self._run("release", lambda: self.manager.unbrake(app))
                elif st.get("protected"):
                    self._run("unprotect", lambda: self.manager.unprotect(app))
                else:
                    self._run("brake", lambda: self.manager.brake(app))

            def _free_now(self) -> None:
                s = self.last
                if s is None:
                    return
                self._run("free", lambda: self.manager.free_memory(s, exclude={os.getpid()}))

            def _undo(self) -> None:
                self._run("undo", self.manager.undo_last)

            def _toggle_auto(self, on: bool) -> None:
                self.auto = bool(on)
                if self.controller is not None:
                    self.controller.auto = self.auto
                if self.auto:
                    self.toast(STRINGS_EN["toast_auto_on"], "accent")
                else:
                    self.director.close()
                    self.toast(STRINGS_EN["toast_auto_off"], "accent")
                self._signature = None
                self.refresh()

            def set_auto(self, on: bool) -> None:
                if self.auto_box.isChecked() != on:
                    self.auto_box.setChecked(on)          # triggers _toggle_auto
                else:
                    self._toggle_auto(on)

            def _sync_login(self) -> None:
                from . import autostart_win
                try:
                    self.login_box.blockSignals(True)
                    self.login_box.setChecked(autostart_win.is_enabled())
                finally:
                    self.login_box.blockSignals(False)

            def _toggle_login(self, on: bool) -> None:
                from . import autostart_win
                ok = autostart_win.enable() if on else autostart_win.disable()
                self.toast(STRINGS_EN["toast_login_on" if on else "toast_login_off"] if ok
                           else STRINGS_EN["toast_login_failed"], "accent" if ok else "warn")
                if not ok:
                    self._sync_login()

            def toast(self, text: str, kind: str = "accent") -> None:
                QtCore, _g, QtWidgets = _qt()
                box = QtWidgets.QFrame()
                box.setObjectName("toast")
                box.setProperty("kind", kind)
                lay = QtWidgets.QHBoxLayout(box)
                lay.setContentsMargins(12, 9, 12, 9)
                lab = QtWidgets.QLabel(text)
                lab.setObjectName("body")
                lab.setWordWrap(True)
                lay.addWidget(lab, 1)
                self.toast_box.addWidget(box)
                self._toasts.append(box)
                while len(self._toasts) > 3:
                    self._toasts.pop(0).deleteLater()

                def drop():
                    if box in self._toasts:
                        self._toasts.remove(box)
                    box.deleteLater()
                QtCore.QTimer.singleShot(14000, drop)
                if hasattr(self, "feed") and self.feed is not None:
                    self.feed("toast", text=text, kind=kind)

            def closeEvent(self, event) -> None:
                """Closing keeps Stillpoint in the tray, like the Linux window."""
                if self.closing:                 # real quit (tray -> Exit)
                    event.accept()
                    return
                event.ignore()
                self.hide()
                if self.feed is not None:
                    self.feed("hint", text=STRINGS_EN["close_hint"])

        return _Window()


def _pulse_icon(p: theme_win.Palette, state: str):
    """The same circle-pulse as the tray icon: track ring + state arc + centre dot."""
    QtCore, QtGui, _widgets = _qt()
    size = 64
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.transparent)
    tr = QtGui.QPainter(pm)
    tr.setRenderHint(QtGui.QPainter.Antialiasing)
    color = theme_win.qcolor(p.warn if state == "choking" else p.accent)   # palette = float RGB
    tr.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 50), 7, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
    tr.drawEllipse(QtCore.QPointF(size / 2, size / 2), 20, 20)
    sweep = {"calm": 0.42, "attention": 0.70, "choking": 1.0}.get(state, 0.42)
    tr.setPen(QtGui.QPen(color, 7, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
    tr.drawArc(QtCore.QRectF(12, 12, 40, 40), 90 * 16, int(-sweep * 360 * 16))
    tr.setPen(QtCore.Qt.NoPen)
    tr.setBrush(color)
    tr.drawEllipse(QtCore.QPointF(size / 2, size / 2), 6, 6)
    tr.end()
    return QtGui.QIcon(pm)


def icon_for(state: str, p: theme_win.Palette | None = None):
    """Window/taskbar icon for a state. Exported for packaging scripts that need a .ico."""
    return _pulse_icon(p or theme_win.palette(), state)



def dump_snapshot(s: Snapshot) -> str:
    """`--diagnose` output: the numbers a Windows bug report should carry."""
    m = s.mem
    lines = [f"memory load {m.load_pct:.0f}%  available {fmt_mb(m.available_kb)} of {fmt_mb(m.total_kb)}",
             f"commit {fmt_mb(m.commit_bytes / cw.MB)} of {fmt_mb(m.commit_limit_bytes / cw.MB)}"
             f"  page file {fmt_mb(m.swap_used_kb)} used",
             f"estimated pressure {s.mem_psi.full_avg10:.0f} / 100"
             f"  (Windows has no PSI; this is a heuristic)",
             f"foreground {s.foreground_key or '-'}  scan {s.scan_ms:.0f} ms"]
    for a in s.apps[:15]:
        tags = ",".join(k for k in ("safe", "brake", "protected", "frozen") if a.applied.get(k))
        lines.append(f"  {a.key:14} {a.label[:28]:28} {a.mb:8.1f} MB  {a.kind:6} "
                     f"{len(a.pids):3} procs {tags}")
    return "\n".join(lines)


def to_json(s: Snapshot) -> str:
    return json.dumps({"t": s.t, "pressure": s.mem_psi.full_avg10, "scan_ms": s.scan_ms,
                       "mem": s.mem.__dict__, "foreground": s.foreground_key,
                       "apps": [{"key": a.key, "label": a.label, "mb": a.mb, "kind": a.kind,
                                 "pids": a.pids, "applied": a.applied} for a in s.apps]}, indent=1)


def python_version_ok() -> bool:
    """PySide6 6.x wheels and our `X | None` annotations both want 3.10; checked at startup."""
    return sys.version_info >= (3, 10)
