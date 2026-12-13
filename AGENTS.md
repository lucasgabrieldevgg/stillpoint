Code first, English product, English codebase.

This project was designed and written for one person's Linux machine (Márcia's laptop:
Linux Mint 22.3, XFCE 4.18, 3.7 GB of RAM) and then ported to Windows. The work rules:

1. **Honest over impressive.** Every number in the UI and the docs comes from a measurement
   on that machine. Claims that could not be reproduced were removed, not reworded
   (`research notes: no "apps open 2× faster"`).
2. **Real management, not a dashboard.** If the app cannot change something, it says so and
   explains what it would need, instead of showing a dead button.
3. **Everything is reversible.** Every write is recorded before it happens; `Undo` and the
   exit path restore the exact previous values. Nothing is killed.
4. **No root, no new packages on Linux.** The permissions the user already has (`memory.low`,
   `memory.high`, `cgroup.freeze` inside their own session) are the whole toolset.
5. **Fail soft.** A missing tray, a missing font, a closed cgroup, an unavailable Windows API:
   the app degrades and keeps measuring. Nothing in the accessory path may raise.
6. **Plain language in the UI.** The person using it is not a systems programmer: no acronyms
   on screen (PSI is "stalling now"), no ALL-CAPS labels, no emoji, sentence case.
7. **English everywhere**: code, docs, commit messages, and the UI on both platforms — the
   app is published in English under its English name, Stillpoint.

## Layout

```
stillpoint/            the Linux app (GTK 3)
  collector.py      /proc + cgroup v2 + PSI -> apps, with memory and pressure
  manager.py        the real actions: protect / brake / pause / resume / open_app / undo
  director.py       the automation rules ("look after it automatically")
  ui.py             the window: gauge, app rows, system page, toasts
  tray.py           StatusNotifierItem tray icon + dbusmenu (no Gtk.StatusIcon)
  bandeja_x11.py    the icon drawing (Cairo)
  theme.py fonts.py visual identity
  win/              the Windows port (PySide6, Win32 through ctypes)
packaging/          launcher, .desktop entries, user installer, icon
docs/               screenshots
tests/              the Windows port test-suite (runs on any OS, simulated Win32)
WINDOWS.md          what the Windows port really does, and what still needs a real PC
```
