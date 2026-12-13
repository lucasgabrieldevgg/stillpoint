"""The director, ported: it turns measurements into Windows-appropriate decisions.

Rules, same spirit as the Linux director (all reversible, only the user's own apps):

1. PROTECT what is in the foreground (the whole foreground process tree): best effort, i.e.
   above-normal priority and "never trimmed" — Windows has no memory.low (see WINDOWS.md).
   Released on its own after a while, so the last app you used does not stay protected.
2. BRAKE a heavy background app when the *estimated* pressure passes a threshold. The brake
   is a CPU brake (priority + EcoQoS); Windows cannot cap memory, so the rule is deliberately
   more conservative than Linux: a bigger default threshold and a smaller default brake TTL.
3. RELEASE the brake when pressure falls, when the app comes back to the foreground, or when
   the brake TTL expires (the manager's safety net).
4. Free memory (trim) only on demand, never on a timer: trimming costs a page fault on every
   page the app touches again, which is exactly what "release memory" tools get wrong.

`Regras` / `Decisao` come from `stillpoint.director` when that module imports (it is pure
dataclasses), so the Linux UI and the rules stay the same shape; otherwise the identical local
definitions below are used, and a warning field records which source is active.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from ..essenciais import is_never_touch, is_signal
from . import collector_win as cw
from .collector_win import App, Snapshot
from .manager_win import Manager

log = logging.getLogger(__name__)

try:
    # Same shapes as the Linux rules (plain dataclasses): one vocabulary, one UI code path.
    from ..director import Decisao as _Decisao, Regras          # noqa: F401
    RULES_SOURCE = "stillpoint.director"
except Exception:                                                # pragma: no cover
    RULES_SOURCE = "stillpoint.win.director_win"                    # the local definitions below

    @dataclass
    class _Decisao:
        """Local fallback, identical fields to `stillpoint.director.Decisao`.

        The Linux director cannot import on Windows (`stillpoint.collector` calls
        `os.getuid()` at module level), so without this the subclass below raised
        NameError and broke the Windows build.
        """

        when: float
        action: str        # protect | brake | pause | release | undo
        app: str
        motivo: str


@dataclass
class Regras:
    protect_foreground: bool = True
    brake_background: bool = True
    pause_dormant: bool = False            # off by default: suspension is the most aggressive step
    undo_on_exit: bool = True
    min_brake_mb: int = 400                # only brake apps that really weigh something
    min_pause_s: int = 900
    protect_release_s: float = 120.0       # let go of a protected app once it is not in front
    # Estimated pressure thresholds (0-100). The brake enters at 55 and leaves at 40: a gap
    # wide enough that a spike does not make it flap; both are constructor arguments.


class Decisao(_Decisao):
    """`stillpoint.director.Decisao` (same four fields) with a typed `reason` alias for `motivo`.

    WHY subclass and not a copy: the Linux rule objects and the port's are then the same type
    for anyone reading the code, and the UI/director can use the English attribute name.
    """

    @property
    def reason(self) -> str:
        return self.motivo


@dataclass
class Estado:
    foreground_key: str = ""
    foreground_since: float = 0.0
    last_foreground: dict[str, float] = field(default_factory=dict)
    braked: dict[str, float] = field(default_factory=dict)
    protected: str = ""
    decisions: list[Decisao] = field(default_factory=list)
    applied: list[Decisao] = field(default_factory=list)


try:
    # Same shapes as the Linux rules (plain dataclasses): one vocabulary, one UI code path.
    from ..director import Decisao as _Decisao, Regras          # noqa: F401
    RULES_SOURCE = "stillpoint.director"
except Exception:                                                # pragma: no cover
    RULES_SOURCE = "stillpoint.win.director_win"                    # the local definitions above


def _get(rules, name: str, default):
    """Feature flags live in both shapes; numbers only in ours. One accessor, no getattr soup."""
    return getattr(rules, name, default)


def can_touch(app: App) -> bool:
    """Only user apps that are not in the safe list are ever changed automatically.

    The same essentials list as Linux (`stillpoint.essenciais`): infrastructure processes, the
    terminal and apps carrying a live session are never braked or frozen here either.
    """
    if app.kind != "app" or not app.controllable or app.applied.get("safe"):
        return False
    return not is_never_touch(app)


class Director:
    """Call `step(snapshot)` once per cycle; it returns the decisions taken in that cycle."""

    def __init__(self, manager: Manager, rules: Regras | None = None,
                 brake_pressure: float | None = None, release_pressure: float | None = None) -> None:
        self.m = manager
        self.r = rules or Regras()
        # The Linux `Regras` thresholds are PSI percentages (12 / 6) and mean something else
        # here, so they are never reused: ours are points of estimated pressure, with a gap
        # (enter 55, leave 40) wide enough that a spike does not make the brake flap.
        self.brake_pressure = 55.0 if brake_pressure is None else brake_pressure
        self.release_pressure = 40.0 if release_pressure is None else release_pressure
        self.st = Estado()
        self.last: Snapshot | None = None          # the snapshot the window last measured

    # ───────────── input ─────────────
    def tick(self, now: float | None = None) -> list[Decisao]:
        """Decide on the snapshot the window just measured (one measurement per cycle)."""
        if self.last is None:
            return self.step(cw.read_snapshot(self.m.api, self.m), now)
        return self.step(self.last, now)

    def step(self, snap: Snapshot, now: float | None = None) -> list[Decisao]:
        now = time.time() if now is None else now
        self._read_foreground(snap, now)
        new: list[Decisao] = []
        pressure = snap.mem_psi.full_avg10

        # 1. protect the foreground tree (best effort, see WINDOWS.md)
        if _get(self.r, "protect_foreground", _get(self.r, "proteger_foco", True)):
            fg = self._foreground_app(snap)
            if fg is not None and fg.key != self.st.protected and can_touch(fg):
                if self.m.protect(fg).ok:
                    self.st.protected = fg.key
                    new.append(self._decide(now, "protect", fg,
                                            "it is in front; Windows has no memory.low, so this is best effort"))
            elif fg is None and self.st.protected:
                old = next((a for a in snap.apps if a.key == self.st.protected), None)
                idle = now - self.st.last_foreground.get(self.st.protected, now)
                if old is not None and idle >= _get(self.r, "protect_release_s", 120.0):
                    self.m.unprotect(old)
                    self.st.protected = ""
                    new.append(self._decide(now, "release", old, "not in front any more"))

        # 2. brake a heavy app that is not in front
        # a live session (conversation, call, open document) is never squeezed below its size
        # by the automation: if the pressure is extreme, the brake is released instead
        if pressure >= self.brake_pressure * 1.8:
            for key in list(self.st.braked):
                app = next((a for a in snap.apps if a.key == key), None)
                if app is not None and is_signal(app) and self.m.unbrake(app).ok:
                    self.st.braked.pop(key, None)
                    new.append(self._decide(now, "release", app,
                                            "it carries a live session and the pressure is extreme"))
        if _get(self.r, "brake_background", _get(self.r, "frear_atras", True)) and pressure >= self.brake_pressure:
            target = self._brake_candidate(snap)
            if target is not None and not is_signal(target):
                r = self.m.brake(target)
                if r.ok:
                    self.st.braked[target.key] = now
                    new.append(self._decide(now, "brake", target,
                                            f"{target.mb:.0f} MB while pressure is estimated at {pressure:.0f}"))

        # 3. release: the app is back in front, pressure fell, or the app is gone
        for key in list(self.st.braked):
            app = next((a for a in snap.apps if a.key == key), None)
            if app is None:
                self.st.braked.pop(key, None)
                continue
            if key == self.st.foreground_key:
                reason = "it is in front again"
            elif pressure <= self.release_pressure:
                reason = "the pressure passed"
            else:
                continue
            if self.m.unbrake(app).ok:
                self.st.braked.pop(key, None)
                new.append(self._decide(now, "release", app, reason))

        # 4. optional: pause what has been out of sight for a long time (never by default)
        if _get(self.r, "pause_dormant", _get(self.r, "pausar_dormente", False)):
            for a in snap.apps:
                if not can_touch(a) or a.key == self.st.foreground_key or a.frozen or a.mb < 150:
                    continue
                if not self.m.can_pause(a) or is_signal(a):
                    continue
                idle = now - self.st.last_foreground.get(a.key, now)
                if idle >= _get(self.r, "min_pause_s", 900) and self.m.pause(a).ok:
                    new.append(self._decide(now, "pause", a, f"not used for {idle / 60:.0f} minutes"))

        self.st.decisions.extend(new)
        del self.st.decisions[:-200]
        return new

    def close(self) -> None:
        """On exit: give every app back its previous state."""
        if _get(self.r, "undo_on_exit", _get(self.r, "desfazer_ao_sair", True)):
            self.m.undo_all()

    # ───────────── queries for the UI ─────────────
    def summary(self) -> list[Decisao]:
        return self.st.applied[-6:][::-1]

    def _decide(self, now: float, action: str, app: App, reason: str) -> Decisao:
        d = Decisao(now, action, app.label, reason)
        self.st.applied.append(d)
        return d

    def _read_foreground(self, snap: Snapshot, now: float) -> None:
        key = snap.foreground_key or ""
        if key != self.st.foreground_key:
            if self.st.foreground_key:
                self.st.last_foreground[self.st.foreground_key] = now
            self.st.foreground_key = key
            self.st.foreground_since = now

    def _foreground_app(self, snap: Snapshot) -> App | None:
        return next((a for a in snap.apps if a.key and a.key == snap.foreground_key), None)

    def _brake_candidate(self, snap: Snapshot) -> App | None:
        cands = [a for a in snap.apps
                 if can_touch(a) and a.key != snap.foreground_key
                 and a.mb >= _get(self.r, "min_brake_mb", 400)
                 and a.key not in self.st.braked and not a.frozen
                 and "brake" not in self.m.settings.get(a.key, {})]
        return max(cands, key=lambda a: a.mb, default=None)


def frase(s: Snapshot, protected: str | None = None) -> str:
    """One honest sentence for a snapshot. `protected` is the label of the app in front.

    The window writes its own longer verdict; this is the short form for logs and --json.
    """
    p = s.mem_psi.full_avg10
    if p >= 75:
        return "The system is struggling for memory."
    if p >= 55:
        return "The memory is getting tight."
    if protected:
        return f"{protected} is protected (best effort)."
    return "Everything is breathing."


def recent(d: Director) -> list[tuple[str, str]]:
    """(sentence, action) of what the director did, newest first, for the Now tab."""
    verbs = {"protect": "protected", "brake": "braked", "release": "released", "pause": "paused",
             "free": "freed memory from"}
    return [(f"{verbs.get(x.action, x.action)} {x.app}", x.action) for x in d.summary()]
