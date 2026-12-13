"""Start with Windows: one value under HKCU, nothing else.

WHY HKCU\\...\\Run and not HKLM, a Startup folder shortcut or a scheduled task: it needs no
admin rights, it is the place Windows' own Settings > Apps > Startup reads, the user can turn
Stillpoint off there without asking anything, and a per-user entry cannot leak to other
accounts. The command always carries `--hidden`, so a login does not pop the window.

`winreg` is only touched from the real adapter (`_Winreg`); tests inject any object with the
same five calls, so the module imports on every OS.
"""
from __future__ import annotations

import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Stillpoint"
HIDDEN_FLAG = "--hidden"


def _quote(arg: str) -> str:
    """Windows command-line quoting: quote runs that contain a space or a separator, so a
    pre-escaped path (C:\\Program Files\\Stillpoint.exe) keeps its backslashes and one path
    still reads as one argument."""
    return f'"{arg}"' if (" " in arg or not arg or chr(92) in arg or "/" in arg) else arg


def launch_command(executable: str | None = None, frozen: bool | None = None,
                   entry: str | None = None) -> str:
    """The command line to store. Frozen exe: "<exe>" --hidden. Script: "<pythonw>"
    "<entry>" --hidden (pythonw so no console window flashes at login)."""
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if frozen:
        exe = executable or sys.executable
        return f"{_quote(exe)} {HIDDEN_FLAG}"
    exe = executable or sys.executable
    target = entry
    if target is None:
        # prefer the .pyw launcher next to the package when there is one
        try:
            from .app_win import default_entry
            target = default_entry()
        except Exception:
            target = "-m stillpoint.win.app_win"
    return f"{_quote(exe)} {target} {HIDDEN_FLAG}"


class _Winreg:
    """The real adapter: exactly the five registry calls this module uses."""

    def __init__(self) -> None:
        import winreg as w
        self.w = w

    def read(self) -> str | None:
        try:
            with self.w.OpenKey(self.w.HKEY_CURRENT_USER, RUN_KEY, 0, self.w.KEY_READ) as k:
                value, _kind = self.w.QueryValueEx(k, VALUE_NAME)
                return value
        except FileNotFoundError:
            return None

    def write(self, command: str) -> None:
        with self.w.CreateKeyEx(self.w.HKEY_CURRENT_USER, RUN_KEY, 0,
                                self.w.KEY_SET_VALUE) as k:
            self.w.SetValueEx(k, VALUE_NAME, 0, self.w.REG_SZ, command)

    def delete(self) -> None:
        with self.w.OpenKey(self.w.HKEY_CURRENT_USER, RUN_KEY, 0, self.w.KEY_SET_VALUE) as k:
            self.w.DeleteValue(k, VALUE_NAME)


_registry = None


def _reg(reg):
    global _registry
    if reg is not None:
        return reg
    if _registry is None:
        _registry = _Winreg()
    return _registry


def enable(reg=None, command: str | None = None) -> bool:
    """Idempotent: writes (or rewrites) the Run value. True when the value is now ours."""
    cmd = command or launch_command()
    try:
        _reg(reg).write(cmd)
    except OSError:
        return False
    return is_enabled(reg, command=cmd)


def disable(reg=None) -> bool:
    """Removes only our value; other programs' Run entries are untouched."""
    r = _reg(reg)
    try:
        if r.read() is None:
            return True
        r.delete()
    except OSError:
        return False
    return r.read() is None


def is_enabled(reg=None, command: str | None = None) -> bool:
    """True when our value exists (and, if `command` is given, points at that command)."""
    try:
        value = _reg(reg).read()
    except OSError:
        return False
    if value is None:
        return False
    return True if command is None else value.strip() == command.strip()
