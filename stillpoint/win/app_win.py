"""Entry point for the Windows port: one process holds the window, the tray and the director.

What this file owns (everything else lives in its own module):
  * the platform gate: on Linux this prints a clear message and exits 2, never a traceback;
  * a single instance: a named mutex plus a named event, so a second launch (task bar pin,
    Run key, desktop shortcut) only brings the running window back and never starts a second
    copy of the director;
  * the GUI-thread discipline: Qt objects are created and touched only on the main thread;
    actions use QThreadPool/QRunnable, whose slots run on the GUI thread;
  * the shutdown contract: undo everything Stillpoint changed, as the Linux app does on exit.

Run:  python -m stillpoint.win.app_win [--hidden] [--demo] [--dry-run] [--diagnose] [--json]
"""
from __future__ import annotations

import logging
import os
import sys

from .platform_check import is_windows, port_message

log = logging.getLogger("stillpoint.win")

MUTEX_NAME = "Local\\Stillpoint.SingleInstance"
WAKE_NAME = "Local\\Stillpoint.Show"


def parse_args(argv: list[str]) -> dict:
    flags = {a for a in argv[1:] if a.startswith("--")}
    return {
        "hidden": "--hidden" in flags,
        "demo": "--demo" in flags,
        "dry_run": "--dry-run" in flags,
        "diagnose": "--diagnose" in flags,
        "json": "--json" in flags,
    }


def default_entry() -> str:
    """Command tail for the Run key when not frozen: prefer the package's .pyw launcher."""
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("Stillpoint.pyw",):
        cand = os.path.join(os.path.dirname(os.path.dirname(here)), name)
        if os.path.exists(cand):
            return f'"{cand}"'
    return "-m stillpoint.win.app_win"


def acquire_single_instance(api_factory=None) -> bool | None:
    """True = we are the only instance; False = another one runs (it was asked to show).

    None when the Win32 call itself is unavailable (tests, unusual hosts): the caller keeps
    going, because refusing to start is worse than a rare duplicate.
    """
    try:
        if api_factory is not None:
            api = api_factory()
        else:
            from .collector_win import api as real_api
            api = real_api()
        first = api.instance_lock(MUTEX_NAME, create=True)
        if not first:
            api.signal_wake(WAKE_NAME)
            return False
        return True
    except OSError as e:
        log.warning("single instance unavailable: %s", e)
        return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="[stillpoint] %(levelname)s %(message)s")

    if not is_windows():
        print(port_message(), file=sys.stderr)
        return 2

    from .ui_win import python_version_ok
    if not python_version_ok():
        print(f"Stillpoint needs Python 3.10 or newer; this is "
              f"{sys.version_info.major}.{sys.version_info.minor}.", file=sys.stderr)
        return 4
    try:
        import PySide6  # noqa: F401
    except ImportError:
        print("Stillpoint needs PySide6 on Windows:  python -m pip install PySide6", file=sys.stderr)
        return 3

    from . import collector_win as cw
    if args["diagnose"]:
        from .ui_win import dump_snapshot, to_json
        s = cw.snapshot()
        print(to_json(s) if args["json"] else dump_snapshot(s))
        return 0
    if not args["demo"]:
        first = acquire_single_instance()
        if first is False:
            return 0                         # the running instance was asked to show itself

    from PySide6.QtCore import QThreadPool, QTimer
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon

    from .director_win import Director, Regras
    from .manager_win import Manager
    from . import tray_win

    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Stillpoint")
    app.setApplicationDisplayName("Stillpoint")
    app.setQuitOnLastWindowClosed(False)

    class Controller:
        """Shared state between window and tray: who owns the director and the auto flag."""

        def __init__(self) -> None:
            self.auto = False
            self.window = None
            self.tray = None

        def tray_update(self, snap) -> None:
            if self.tray is not None:
                p = snap.mem_psi.full_avg10
                self.tray.update(tray_win.state_for(p), p)
                self.tray.set_auto(self.auto)

        def set_auto(self, on: bool) -> None:
            self.auto = bool(on)
            if self.window is not None:
                self.window.set_auto(self.auto)
            if self.tray is not None:
                self.tray.set_auto(self.auto)

        def open(self) -> None:
            if self.window is not None:
                self.window.showNormal()
                self.window.raise_()
                self.window.activateWindow()

        def release_all(self) -> None:
            manager.undo_all()
            if self.window is not None:
                self.window.toast("Everything released: apps are back to normal.", "accent")

        def quit(self) -> None:
            try:
                director.close()             # undo_on_exit: restore every change
            finally:
                if self.tray is not None:
                    self.tray.close()
                if self.window is not None:
                    self.window.closing = True
                    self.window.close()
                app.quit()

    if args["demo"]:
        from .sim_win import demo_api
        api = demo_api()
        manager = Manager(api=api)

        def snap_fn():
            # The sim is stateful (trims shrink working sets), so each cycle starts fresh:
            # a demo should show a stable, believable desktop.
            api.procs = demo_api().procs
            return cw.read_snapshot(api, manager)
    else:
        manager = Manager(dry_run=args["dry_run"])
        snap_fn = lambda: cw.read_snapshot(manager.api, manager)   # noqa: E731

    director = Director(manager, Regras())
    controller = Controller()
    controller.auto = False

    from .ui_win import Window
    controller.window = Window(director, manager, controller, hidden=args["hidden"], snap_fn=snap_fn)
    win = controller.window
    win.controller = controller

    if QSystemTrayIcon.isSystemTrayAvailable():
        controller.tray = tray_win.Tray(app, controller.open, controller.set_auto,
                                         controller.release_all, controller.quit)
        win.tray = controller.tray
    elif not args["hidden"]:
        win.show()

    # A second launch pokes the wake event; blocking on it would freeze Qt, so it waits on a
    # worker thread and only posts a callback to the GUI thread.
    # NOTE: the window Stillpoint shows on start lives only in this process, so a second launch
    # only helps while this one is alive (documented in WINDOWS.md).
    if not args["demo"]:
        try:
            api = manager.api
            def watch() -> None:
                while True:
                    api.wait_wake(WAKE_NAME, 1.0)
                    QTimer.singleShot(0, controller.open)
            pool = QThreadPool.globalInstance()
            from PySide6.QtCore import QRunnable
            class Runner(QRunnable):
                def run(self) -> None:
                    watch()
            pool.start(Runner())
        except OSError:
            pass

    if not args["hidden"]:
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
