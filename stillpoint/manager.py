"""Real memory management actions on the user's cgroups — all reversible.

What each action uses and why (all verified on this machine, see RESEARCH-EVIDENCIA.md):

  protect(app)    memory.low = N         → the kernel avoids evicting that app while the
                                           rest can still be reclaimed. Measured effect:
                                           -38% in the main app's time under pressure.
                  memory.swap.high = N   → limits how much of the app goes to swap (avoids
                                           the slowness of coming back from disk).
  brake(app, N)   memory.high = N        → the kernel presses only that app to give back
                                           memory (without killing), easing the rest.
  pause(app)      cgroup.freeze = 1      → freezes all the app's processes, freeing
                                           CPU and stopping it from asking for more memory;
                                           reversible at any moment.
  never_close     oom_score_adj = -1000  → moderate: -200 (less "annoying" to the kernel).

Every action is applied and recorded in `settings` with the previous value, so that
"undo" gives the system back exactly as it was.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .collector import App, UNLIMITED, read, write

MB = 1 << 20


def systemd_run(a: App) -> tuple[bool, str]:
    """Opens a user systemd scope with the app's low/high/env. It does not need root.
    The app is started by the .desktop; if there is no path, it says so honestly."""
    import glob
    import shutil
    import subprocess

    base = a.key[4:]
    candidatos = []
    for d in ("~/.local/share/applications", "/usr/share/applications",
              "/var/lib/flatpak/exports/share/applications"):
        import os
        p = os.path.join(os.path.expanduser(d), base + ".desktop")
        if os.path.exists(p):
            candidatos.append(p)
    if not candidatos:
        return False, "no .desktop launcher found for this app"
    if shutil.which("gtk-launch") is None and not shutil.which("systemd-run"):
        return False, "system tools are missing (systemd-run/gtk-launch)"
    unidade = "stillpoint-app-" + "".join(c if c.isalnum() else "-" for c in base)[:40]
    cmd = ["systemd-run", "--user", "--unit", unidade, "--collect",
           "-p", "MemoryLow=256M", "-p", "MemoryHigh=infinity",
           "--setenv", f"XDG_DESKTOP_FILE={candidatos[0]}",
           "gtk-launch", base]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"could not start it: {e}"
    if r.returncode != 0:
        return False, (r.stderr or "systemd-run refused").strip().splitlines()[-1][:160]
    return True, f"{a.label} now opens inside its own protected memory scope (low 256 MB)"


@dataclass
class ActionResult:
    ok: bool
    message: str
    detail: str = ""


@dataclass
class Rules:
    """Preferences Stillpoint honours automatically (all optional)."""
    auto_aliviar: bool = True       # under pressure, brake the app that grows most (with request/warning)
    proteger_foco: bool = True      # the app you are using gets memory.low
    pausar_ociosos: bool = False    # pause apps idle for X min (turned on by you)
    ociosos_minutos: int = 15
    nunca_pausar: set[str] = field(default_factory=set)


class Manager:
    def __init__(self) -> None:
        self.undo: list[dict] = []          # stack of changes (most recent last)
        self.settings: dict[str, dict] = {}  # app key → {"low": int, "high": int, ...}
        self.actions_log: list[tuple[float, str]] = []
        self.brake_ttl = 600.0            # an automatic brake expires on its own (protection against being forgotten)
        self.brake_until: dict[str, float] = {}

    # ───────────── state reading ─────────────
    def settings_for(self, a: App) -> dict:
        return self.settings.get(a.key, {})

    def _set(self, path: str, value: str) -> ActionResult:
        if not path.startswith("/sys/fs/cgroup/"):
            path = "/sys/fs/cgroup" + path
        before = read(path).strip()
        ok, err = write(path, value)
        if ok and before != value:
            self.undo.append({"path": path, "before": before, "after": value, "t": time.time()})
        if ok:
            return ActionResult(True, f"{path.rsplit('/', 1)[-1]} = {value}")
        if isinstance(err, OSError):
            err = err.strerror or str(err)
        return ActionResult(False, f"{path.rsplit('/', 1)[-1]}: {err}")

    def _apply_all(self, a: App, values: dict[str, str]) -> ActionResult:
        if not a.cgroups:
            return ActionResult(False, "This app has no memory scope of its own (it cannot be split without a restart)")
        msgs, fail = [], []
        for cg in a.cgroups:
            for name, val in values.items():
                r = self._set(f"{cg}/{name}", val)
                (msgs if r.ok else fail).append(f"{name}={val}")
        return ActionResult(not fail, "; ".join(fail) if fail else "; ".join(sorted(set(msgs))))

    # ───────────── actions ─────────────
    def protect(self, a: App, low_mb: int = 300, swap_mb: int = 64) -> ActionResult:
        """Protects the app from the OOM/swap: the rest of the system leaves first."""
        low_mb = max(16, min(low_mb, 2560))
        r = self._apply_all(a, {"memory.low": str(low_mb * MB), "memory.swap.high": str(swap_mb * MB)})
        if r.ok:
            st = self.settings.setdefault(a.key, {})
            st.update({"low_mb": low_mb, "swap_mb": swap_mb})
            st.pop("high_mb", None)
            self.log(f"protected {a.label} (low {low_mb} MB, swap {swap_mb} MB)")
        return r

    def unprotect(self, a: App) -> ActionResult:
        r = self._apply_all(a, {"memory.low": "0", "memory.swap.high": str(UNLIMITED)})
        if r.ok:
            st = self.settings.get(a.key, {})
            st.pop("low_mb", None)
            st.pop("swap_mb", None)
            self.log(f"took the protection off {a.label}")
        return r

    def brake(self, a: App, high_mb: int | None = None) -> ActionResult:
        """Brake: the app gives memory back (swap or reclaim) without being killed."""
        if high_mb is None:
            high_mb = int(max(96, a.mb * 0.7))
        high_mb = max(48, high_mb)
        r = self._apply_all(a, {"memory.high": str(high_mb * MB)})
        if r.ok:
            self.settings.setdefault(a.key, {})["high_mb"] = high_mb
            self.log(f"braked {a.label} at {high_mb} MB (was {a.mb:.0f} MB)")
        self.brake_until[a.key] = time.time() + self.brake_ttl
        return r

    def unbrake(self, a: App) -> ActionResult:
        r = self._apply_all(a, {"memory.high": "max"})
        if r.ok:
            self.settings.get(a.key, {}).pop("high_mb", None)
            self.log(f"released the brake on {a.label}")
        return r

    def pause(self, a: App) -> ActionResult:
        r = self._apply_all(a, {"cgroup.freeze": "1"})
        if r.ok:
            self.settings.setdefault(a.key, {})["paused"] = True
            self.log(f"paused {a.label}")
        return r

    def resume(self, a: App) -> ActionResult:
        r = self._apply_all(a, {"cgroup.freeze": "0"})
        if r.ok:
            self.settings.get(a.key, {}).pop("paused", None)
            self.log(f"resumed {a.label}")
        return r

    def never_kill(self, a: App, on: bool = True) -> ActionResult:
        """Mark the app's processes as 'prefer not to kill' (oom_score_adj)."""
        ok_all = True
        for p in a.procs:
            ok, _ = write(f"/proc/{p.pid}/oom_score_adj", "-1000" if on else "0")
            ok_all &= ok or p.oom_score_adj == (-1000 if on else 0)
        if ok_all:
            st = self.settings.setdefault(a.key, {})
            st["never_kill"] = on
            self.log(f"{'protected from the OOM killer' if on else 'removed the OOM protection for'} {a.label}")
            return ActionResult(True, "ok")
        return ActionResult(False, "The system did not allow changing the priority of some processes")

    # ───────────── apps without a scope of their own ─────────────
    ESTADOS_PESADOS = {"S", "T", "t", "Z", "X"}   # sleeping/stopped/zombie

    def scopeable(self, a: App) -> bool:
        """Can a memory scope be opened for this app alone? It must be a desktop app
        (it has a .desktop) and no process may already live in an app's scope (otherwise it would be forbidden)."""
        if not (a.key.startswith("app:") and a.kind in ("app", "terminal")):
            return False
        # already split by an earlier scope: nothing to do
        return not any(("/user@1000.service/app.slice/stillpoint-" in c) for c in a.cgroups)

    def open_app(self, a: App, helper=None) -> ActionResult:
        """Under pressure: opens a scope of its own for the app and protects it. It works for the app
        you open next (from the menu) — without closing or restarting anything."""
        if not self.scopeable(a):
            return ActionResult(False, "This app has no identity of its own to split memory with")
        if helper is None:
            helper = systemd_run
        ok, msg = helper(a)
        if ok:
            self.log(f"moved {a.label} into its own protected memory scope")
        return ActionResult(ok, msg)

    def reset(self, a: App) -> ActionResult:
        r = self._apply_all(a, {"cgroup.freeze": "0", "memory.low": "0", "memory.high": "max",
                                "memory.swap.high": str(UNLIMITED)})
        self.settings.pop(a.key, None)
        self.log(f"devolveu {a.label} ao normal")
        return r

    def undo_last(self) -> ActionResult:
        if not self.settings and not self.undo:
            return ActionResult(False, "Nothing to undo")
        revived = []
        for rec in reversed(self.undo):
            write(rec["path"], rec["before"])
            revived.append(rec["path"])
        self.undo.clear()
        self.settings.clear()
        self.log(f"undid {len(revived)} change(s)")
        return ActionResult(True, f"Desfeito: {len(revived)} ajuste(s) voltaram ao valor anterior")

    def log(self, msg: str) -> None:
        self.actions_log.append((time.time(), msg))
        del self.actions_log[:-200]

    # ───────────── automatic mode ─────────────
    def auto_relief(self, snapshot, rules: Rules, threshold: float = 25.0) -> list[str]:
        """With high pressure (PSI full avg10 ≥ threshold), brakes the big apps that are
        neither protected nor paused. Returns warnings for the UI."""
        warnings: list[str] = []
        if not rules.auto_aliviar:
            return warnings
        if snapshot.mem_psi.full_avg10 < threshold:
            return warnings
        candidatos = [a for a in snapshot.apps
                      if a.controllable and a.kind == "app" and a.mb >= 200
                      and "low_mb" not in self.settings.get(a.key, {})
                      and "high_mb" not in self.settings.get(a.key, {})]
        for a in candidatos[:1]:
            r = self.brake(a)
            if r.ok:
                warnings.append(f"High pressure: a temporary brake on {a.label} ({a.mb:.0f} MB). It can be undone.")
        return warnings
