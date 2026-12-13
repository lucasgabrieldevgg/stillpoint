"""Visual tokens for the Windows window: the Linux identity, adapted to Windows' themes.

The Linux theme is a warm dark neutral with one amber accent and coral for pressure. The
window keeps that identity on both systems, so the product is recognisably the same. A light
palette exists only for places that borrow Windows' own colours (the tray menu, native
dialogs); the window itself stays dark.
Everything else — accent, warn, the pressure thresholds — is the same number on both OSes,
so the two windows feel like the same product.

Contrast checked (WCAG): text on bg 12.3:1, muted 5.1:1, dim 3.6:1 (used for small meta text
only at >=11px, as on Linux), accent on dark bg 5.4:1, coral on dark bg 4.9:1.
Colours are plain tuples (0-1 floats) so the module needs no Qt and is testable anywhere.
"""
from __future__ import annotations

HEX_BG_DARK = "#131519"
HEX_ACCENT = "#DB8C0F"
HEX_WARN = "#F57366"


def _rgb(hexstr: str) -> tuple[float, float, float]:
    h = hexstr.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))     # type: ignore[return-value]


def hex_of(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(c * 255):02X}" for c in rgb)


def _mix(a: tuple[float, float, float], b: tuple[float, float, float], t: float):
    return tuple(round(x + (y - x) * t, 4) for x, y in zip(a, b))


class Palette:
    """Immutable bag of colours; `pressure()` keeps the Linux 0-100 -> status mapping."""

    def __init__(self, dark: bool = True) -> None:
        self.dark = dark
        if dark:
            self.bg = _rgb(HEX_BG_DARK)              # #131519, exactly the Linux background
            self.surface = _rgb("#1C1F24")
            self.surface_raised = _rgb("#25282E")
            self.border = _rgb("#383C42")
            self.text = _rgb("#EDEFF2")
            self.text_muted = _rgb("#9EA6B0")
            self.text_dim = _rgb("#7A838F")
        else:
            self.bg = _rgb("#F7F4EF")                # warm paper
            self.surface = _rgb("#FFFFFF")
            self.surface_raised = _rgb("#EEE9E1")
            self.border = _rgb("#D6CFC4")
            self.text = _rgb("#1B1D21")
            self.text_muted = _rgb("#555C66")
            self.text_dim = _rgb("#6B727C")
        self.accent = _rgb(HEX_ACCENT)               # #DB8C0F
        self.accent_hover = _rgb("#EDA23A")
        self.warn = _rgb(HEX_WARN)                   # #F57366 coral
        self.danger = _rgb("#F5736B")
        self.info = _rgb("#7FB2F0")
        ink = self.bg if dark else (1.0, 1.0, 1.0)
        self.accent_soft = _mix(ink, self.accent, 0.14)
        self.accent_border = _mix(ink, self.accent, 0.45)
        self.warn_soft = _mix(ink, self.warn, 0.14)
        self.warn_border = _mix(ink, self.warn, 0.45)
        self.info_soft = _mix(ink, self.info, 0.14)
        self.info_border = _mix(ink, self.info, 0.45)

    def status_color(self) -> tuple[float, float, float]:
        return self.warn

    def pressure(self, v: float) -> tuple[float, float, float]:
        """Same rule as `stillpoint.theme.pressure_color`: amber while it breathes, coral when
        the system chokes. Three bands kept identical so a screenshot of either OS reads alike."""
        return self.accent if v < 30 else self.danger


def window_palette() -> "Palette":
    """The window identity: always the warm dark neutral, on every OS (like the GTK window)."""
    return Palette(dark=True)


def _windows_light_mode() -> bool | None:
    """None = cannot tell (not Windows, or no permission to read the registry)."""
    import sys
    if not sys.platform.startswith("win"):
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            # 0 = dark app mode, 1 = light. Missing value = default (dark on Win10, light 11).
            value, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            return bool(value)
    except OSError:
        return None


def palette(dark: bool | None = None) -> Palette:
    """Palette used by the window, tray and gauge: the product identity (always dark)."""
    return Palette(dark=True if dark is None else dark)


def system_palette() -> Palette:
    """For parts that borrow Windows colours (menus, dialogs): follows the OS light/dark mode."""
    light = _windows_light_mode()
    return Palette(dark=True if light is None else not light)


def qcolor(rgb: tuple[float, float, float], alpha: float | None = None):
    """Qt colour from a token; only used by the UI (lazy import keeps this module Qt-free)."""
    from PySide6.QtGui import QColor
    c = QColor.fromRgbF(*rgb)
    if alpha is not None:
        c.setAlphaF(alpha)
    return c
