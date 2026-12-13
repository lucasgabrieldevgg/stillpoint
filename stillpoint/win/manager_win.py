"""Real actions on Windows processes — every one reversible, every one recorded.

What the Linux manager does with cgroups has no Windows counterpart; here is the honest
mapping (details and limits in WINDOWS.md):

  brake(app)      priority -> IDLE (heavy) / BELOW_NORMAL (light) and, when Windows supports
                  it, EcoQoS execution-speed throttling. Windows cannot *cap* memory the way
                  memory.high does: this is a CPU brake that keeps the app alive and slows it
                  down so the rest of the machine breathes.
  release(app)    (Linux: unbrake) restores the exact previous priority class and throttle
                  flag recorded at brake time. Thread priorities are never changed: a
                  `release` that only half-restores would be worse than none (see
                  `app_win --diagnose` for thread priorities).
  protect(app)    Windows has no memory.low. Best effort: ABOVE_NORMAL priority, remember the
                  app as "never a trim target", and keep its children out of EcoQoS. It does
                  NOT reserve pages and cannot stop the kernel trimming or paging the app.
  free_memory()   EmptyWorkingSet on background trees only: never the foreground tree, never
                  a protected app, never the safe list. Reports what it really released.
  pause/resume    NtSuspendProcess / NtResumeProcess (undocumented, used by Process Explorer
                  and countless tools). Refused for the safe list and for apps that own a
                  visible window. We record whether *we* suspended: one resume undoes one
                  suspend, and a relaunch through `open_paused` is never auto-resumed.
  never_kill      analogue of oom_score_adj -1000: out of trims, EcoQoS off.

Contract from `stillpoint.manager.Manager`, kept on purpose: same action names, an
`ActionResult`, `brake_ttl`/`brake_until`, and an undo stack that remembers the *previous*
value and reverts **newest first, exactly once per record**. Each `Record` knows how to
revert itself, so what is recorded is exactly what can be restored.
`Manager(dry_run=True)` runs on a simulated API (`sim_win.SimApi`): nothing is touched.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

from . import collector_win as cw
from .collector_win import App, C

log = logging.getLogger(__name__)

MB = cw.MB


@dataclass
class ActionResult:
    ok: bool
    message: str
    detail: str = ""


@dataclass
class Record:
    """One reversible change, with the value found *before* it was applied."""
    kind: str                  # priority | throttle | suspend
    pid: int
    previous: object
    current: object
    undoable: bool = True      # a relaunch-paused app is resumed by the user, not by undo
    note: str = ""
    key: str = ""              # app key ("pid:1234"), so undo can drop that app's flags

    def revert(self, api) -> None:
        """Undo exactly this change. A process that no longer exists is already undone:
        OSError 87 (ERROR_INVALID_PARAMETER from OpenProcess) is success, not a failure,
        and neither is KeyError from a layer that has simply forgotten the pid."""
        if self.kind == "priority":
            try:
                with api.with_handle(self.pid, C.PROCESS_SET_INFORMATION) as h:
                    api.set_priority(h, int(self.previous))
            except (OSError, KeyError) as e:
                if isinstance(e, OSError) and not _gone(e):
                    raise
        elif self.kind == "throttle":
            try:
                api.set_throttled(self.pid, bool(self.previous))
            except (OSError, KeyError) as e:
                if isinstance(e, OSError) and not _gone(e):
                    raise
        elif self.kind == "suspend":
            try:
                api.resume(self.pid)
            except (OSError, KeyError) as e:
                if isinstance(e, OSError) and not _gone(e):
                    raise
        else:
            raise OSError(0, f"unknown undo record kind {self.kind}")

    def describe(self) -> str:
        if self.kind == "priority":
            return f"priority of pid {self.pid} back to {cw.priority_name(int(self.previous))}"
        if self.kind == "throttle":
            return f"{'low power mode' if self.previous else 'normal power'} of pid {self.pid}"
        return f"resume pid {self.pid}"


def _code(e: OSError) -> int:
    """The Win32 error number. `args[0]` is the fallback because a layer may raise a plain
    OSError(87) without filling winerror."""
    return int(getattr(e, "winerror", 0) or 0) or int(e.args[0] if e.args and isinstance(e.args[0], int) else 0)


def _gone(e: OSError) -> bool:
    """The process closed under us: ERROR_INVALID_PARAMETER from OpenProcess, or the Nt*
    status NT_STATUS_PROCESS_NO_TASK (0xC000010A), which is an OSError args[0], not a winerror."""
    return _code(e) in (C.ERROR_INVALID_PARAMETER, 0xC000010A)


def not_allowed(winerror: int) -> str:
    return f"not allowed (error {winerror})" if winerror else "not allowed"


def _err(e: OSError) -> str:
    """Access denied is the one error a user hits on purpose (a game, an antivirus-protected
    app), so it gets the same wording as the refusals the manager writes itself."""
    code = _code(e)
    if code == C.ERROR_ACCESS_DENIED:
        return not_allowed(code)
    return f"error {code}" if code else (e.strerror or str(e) or "failed")


class Manager:
    def __init__(self, dry_run: bool = False, api=None) -> None:
        if api is not None:
            self.api = api
        elif dry_run:
            from .sim_win import SimApi
            self.api = SimApi()
        else:
            self.api = cw.api()
        self.dry_run = dry_run
        self.undo: list[Record] = []
        self.settings: dict[str, dict] = {}
        self.actions_log: list[tuple[float, str]] = []
        self.brake_ttl = 600.0            # same safety expiry as Linux: a brake cannot be forgotten
        self.brake_until: dict[str, float] = {}
        self.ecoqos = False if dry_run else self._probe_ecoqos()

    def _probe_ecoqos(self) -> bool:
        """EcoQoS = Win10 1607+ AND not policy-disabled, so it is probed, never assumed."""
        try:
            return bool(self.api.has_ecoqos())
        except OSError:
            return False

    # ───────────── state ─────────────
    def settings_for(self, a: App) -> dict:
        return self.settings.get(a.key, {})

    def is_protected(self, key: str) -> bool:
        """True while a "raise to ABOVE_NORMAL" of this app is still on the undo stack.

        WHY the stack and not `settings`: the stack is what undo will revert, so anything
        else could advertise a protection that `undo_all` has already given back.
        """
        return any(r.key == key and r.current == C.ABOVE_NORMAL_PRIORITY_CLASS for r in self.undo)

    def _conflict(self, a: App, verb: str) -> ActionResult | None:
        if a.applied.get("safe") or a.kind == "system":
            return ActionResult(False, f"Stillpoint never {verb}s Windows system processes ({a.label}).")
        if a.kind == "self":
            return ActionResult(False, f"Stillpoint does not {verb} itself.")
        if not a.pids:
            return ActionResult(False, f"No process of {a.label} could be measured.")
        return None

    def _ensure_root_record(self, a: App) -> None:
        """Record the root as it is BEFORE the first change of this app, so that a full
        `release` can put back exactly the class the app had before Stillpoint touched it
        (otherwise a later brake or protect would hide the original value)."""
        st = self.settings.setdefault(a.key, {})
        if "root_before" in st or not a.root_pid:
            return
        try:
            with self.api.with_handle(a.root_pid, C.PROCESS_QUERY_LIMITED_INFORMATION) as h:
                st["root_before"] = self.api.get_priority(h)
        except OSError:
            pass

    def _set_class(self, pid: int, cls: int) -> tuple[bool, int | None, int]:
        """(ok, previous, winerror) for one pid. Opens once and reads the old class inside."""
        try:
            with self.api.with_handle(pid, C.PROCESS_SET_INFORMATION | C.PROCESS_QUERY_LIMITED_INFORMATION) as h:
                prev = self.api.get_priority(h)
                if prev != cls:
                    self.api.set_priority(h, cls)
            return True, prev, 0
        except OSError as e:
            if _gone(e):
                return True, None, 0             # died mid-action: nothing left to change
            return False, None, _code(e)
        except Exception:          # a handle layer that misbehaves must not sink the action
            log.exception("unexpected failure changing pid %s", pid)
            return False, None, 0

    def _summary(self, what: str, a: App, done: list[int], refused: list[tuple[int, int]]) -> ActionResult:
        if done and not refused:
            return ActionResult(True, f"{what}: {a.label} ({len(done)} process{'es' if len(done) > 1 else ''}).")
        if done:
            detail = ", ".join(f"{pid} {not_allowed(err)}" for pid, err in refused)
            return ActionResult(True, f"{what}: {a.label}, {len(done)} of {len(done) + len(refused)} processes; "
                               f"windows refused {detail}.", detail)
        detail = ", ".join(f"{pid} {not_allowed(err)}" for pid, err in refused)
        return ActionResult(False, f"Windows did not allow changing {a.label}: {detail}.", detail)

    # ───────────── brake / release ─────────────
    def brake(self, a: App, high_mb: int | None = None, throttle: bool = True) -> ActionResult:
        """Lower priority (+EcoQoS if available): the app runs, just more slowly."""
        if (bad := self._conflict(a, "brake")) is not None:
            return bad
        # heavy apps go to IDLE, light ones only to BELOW_NORMAL: IDLE starves a small app
        # that the user still touches, and the goal is to slow it, not to hurt it
        cls = C.IDLE_PRIORITY_CLASS if a.mb >= 1200 else C.BELOW_NORMAL_PRIORITY_CLASS
        self._ensure_root_record(a)
        done: list[int] = []
        refused: list[tuple[int, int]] = []
        records: list[Record] = []
        for p in sorted(a.procs, key=lambda p: p.pid):
            ok, prev, err = self._set_class(p.pid, cls)
            if not ok:
                refused.append((p.pid, err))
                continue
            done.append(p.pid)
            if prev is not None and prev != cls:
                records.append(Record("priority", p.pid, prev, cls, key=a.key))
            if throttle and self.ecoqos:
                try:
                    self.api.set_throttled(p.pid, True)
                    records.append(Record("throttle", p.pid, False, True, key=a.key))
                except OSError:
                    pass           # not every process accepts it; priority alone still counts
        if done:
            self.undo.extend(records)
            self.settings.setdefault(a.key, {})["brake"] = {"class": cls, "throttle": self.ecoqos}
            self.brake_until[a.key] = time.time() + self.brake_ttl
        r = self._summary(f"Braked ({cw.priority_name(cls)})", a, done, refused)
        if r.ok:
            self.log(f"braked {a.label} ({a.mb:.0f} MB)")
        return r

    def unbrake(self, a: App) -> ActionResult:
        """Restore brake-time priority and throttle flag, newest record first (mirror order)."""
        if (bad := self._conflict(a, "release")) is not None:
            return bad
        pids = {p.pid for p in a.procs} | {a.root_pid}
        reverted = 0
        failed: list[str] = []
        for rec in [r for r in reversed(self.undo) if r.pid in pids and r.kind in ("priority", "throttle")]:
            if not rec.undoable:
                continue
            try:
                rec.revert(self.api)
            except OSError as e:
                failed.append(f"{rec.describe()}: {_err(e)}")
                continue
            self.undo.remove(rec)
            reverted += 1
        before = self.settings.get(a.key, {}).get("root_before")
        if before is not None and a.root_pid:
            self._set_class(a.root_pid, int(before))
        self.settings.setdefault(a.key, {}).pop("brake", None)
        self.brake_until.pop(a.key, None)
        if reverted and not failed:
            self.log(f"released {a.label}")
            return ActionResult(True, f"Released {a.label}: {reverted} change{'s' if reverted != 1 else ''} restored.")
        if reverted:
            return ActionResult(True, f"Partly released {a.label}; could not restore: " + "; ".join(failed) + ".")
        if failed:
            return ActionResult(False, f"Could not release {a.label}: " + "; ".join(failed) + ".")
        return ActionResult(False, f"{a.label} had no brake applied.")

    # ───────────── protect ─────────────
    def protect(self, a: App, low_mb: int = 300, swap_mb: int = 64) -> ActionResult:
        """Windows has no memory.low, so this is best effort only: ABOVE_NORMAL priority +
        never a trim target in free_memory() + children kept out of EcoQoS. It reserves no memory and
        cannot prevent the kernel from trimming or paging the app. The Linux signature
        (low_mb, swap_mb) is kept so director code reads the same; both are informational."""
        del low_mb, swap_mb
        if (bad := self._conflict(a, "protect")) is not None:
            return bad
        self._ensure_root_record(a)
        done: list[int] = []
        refused: list[tuple[int, int]] = []
        records: list[Record] = []
        for p in sorted(a.procs, key=lambda p: p.pid):
            ok, prev, err = self._set_class(p.pid, C.ABOVE_NORMAL_PRIORITY_CLASS)
            if not ok:
                refused.append((p.pid, err))
                continue
            done.append(p.pid)
            if prev is not None and prev != C.ABOVE_NORMAL_PRIORITY_CLASS:
                records.append(Record("priority", p.pid, prev, C.ABOVE_NORMAL_PRIORITY_CLASS, key=a.key))
            if self.ecoqos:
                try:
                    self.api.set_throttled(p.pid, False)
                except OSError:
                    pass
        if done:
            self.undo.extend(records)
            self.settings.setdefault(a.key, {})["protected"] = True
        r = self._summary("Protected (above normal, never trimmed by Stillpoint)", a, done, refused)
        if r.ok:
            self.log(f"protected {a.label}")
        return r

    def unprotect(self, a: App) -> ActionResult:
        self.settings.get(a.key, {}).pop("protected", None)
        pids = {p.pid for p in a.procs} | {a.root_pid}
        self._release_records(pids, lambda r: r.kind == "priority" and r.current == C.ABOVE_NORMAL_PRIORITY_CLASS)
        self.log(f"stopped protecting {a.label}")
        return ActionResult(True, f"{a.label} is no longer protected.")

    def _release_records(self, pids: set[int], pred) -> None:
        for rec in [r for r in reversed(self.undo) if r.pid in pids and pred(r)]:
            try:
                rec.revert(self.api)
                self.undo.remove(rec)
            except OSError:
                pass

    # ───────────── free memory ─────────────
    def free_memory(self, snap: cw.Snapshot | None = None, min_mb: float = 40.0,
                    max_apps: int = 4, exclude: set[int] | None = None) -> ActionResult:
        """Trim background working sets and report the real byte count.

        Never the foreground tree (a user-visible stall), never a protected app (that is the
        promise protect() makes), never the safe list, never a suspended app (its pages return
        the moment it runs), never a shell/language host (python, node: that is the user's
        own terminal work). The system file cache is not touched: SetSystemFileCacheSize is
        machine-wide and needs admin.
        """
        s = snap or cw.read_snapshot(self.api, self)
        excl = set(exclude or ())
        cands = [a for a in s.apps
                 if a.key != s.foreground_key and a.root_pid not in excl
                 and not any(p in excl for p in a.pids)
                 and not a.applied.get("safe") and not a.frozen
                 and not self.settings.get(a.key, {}).get("protected")
                 and a.kind == "app" and a.mb >= min_mb]
        cands.sort(key=lambda a: -a.mb)
        cands = cands[:max_apps]
        trimmed = blocked = 0
        freed = 0
        for a in cands:
            a_freed = 0
            for p in sorted(a.procs, key=lambda p: -p.working_set):
                try:
                    a_freed += int(self.api.empty_working_set(p.pid))
                    trimmed += 1
                except OSError:
                    blocked += 1
            freed += a_freed
            if a_freed:
                self.log(f"trimmed {a.label}: {a_freed / MB:.0f} MB")
        detail = f"trimmed={trimmed} blocked={blocked} freed_mb={freed / MB:.1f} apps={len(cands)}"
        if not cands:
            return ActionResult(False, "Nothing to trim: no background app is big enough or allowed.", detail)
        if not trimmed:
            return ActionResult(False, "Windows did not allow trimming any process here.", detail)
        if freed == 0:
            return ActionResult(False, "Windows had nothing to release: the pages were already trimmed.", detail)
        msg = (f"Released about {freed / MB:.0f} MB from {len(cands)} background "
               f"app{'s' if len(cands) != 1 else ''}; {trimmed} process{'es' if trimmed != 1 else ''} trimmed")
        if blocked:
            msg += f", {blocked} could not be opened"
        return ActionResult(True, msg + ".", detail)

    # ───────────── pause / resume ─────────────
    def _owns_visible_window(self, a: App, excl: set[int]) -> bool:
        fn = getattr(self.api, "owns_visible_window", None)
        return bool(fn(a.pids, excl)) if fn else False

    def _pausable(self, a: App) -> bool:
        """Shells and language hosts (python, node, powershell) are not apps: NtSuspendProcess
        on one of them freezes the terminal or the tool that spawned it. Refused unless the
        manager started the process itself (that one cannot be important)."""
        for p in a.procs:
            name = p.name.lower()
            if name in cw.NEVER_SUSPEND_PROCS and p.pid not in getattr(self.api, "detached_children", ()):
                return False
        return True

    def can_pause(self, a: App) -> bool:
        """Same rule as `pause`, without side effects, for the director and the UI."""
        return self._pausable(a) and a.kind == "app" and bool(a.pids) and not a.applied.get("safe")

    def pause(self, a: App, confirm_window: bool = False, excl: set[int] | None = None) -> ActionResult:
        """Suspend the whole tree. NtSuspendProcess is undocumented but ubiquitous; it takes
        one count per call, so one resume undoes one pause — hence we check for an earlier
        suspension count via Thread32 before adding one."""
        if (bad := self._conflict(a, "pause")) is not None:
            return bad
        if not self._pausable(a):
            return ActionResult(False, f"{a.label} is a shell, a language host or an Electron app; "
                               "suspending it misbehaves, so Stillpoint does not pause it.")
        excl = set(excl or ())
        if not confirm_window and self._owns_visible_window(a, excl):
            return ActionResult(False, f"{a.label} has a window open, so pausing would look like a crash. "
                               "Close it first.")
        # `excl` (the front app and Stillpoint itself when the director decides) is never
        # suspended: the window owner is spared with confirm_window, everyone else too
        targets = [p for p in a.procs if p.pid not in excl]
        done: list[int] = []
        refused: list[tuple[int, int]] = []
        records: list[Record] = []
        for p in sorted(targets, key=lambda p: p.pid):
            try:
                counts = self.api.thread_suspend_counts(p.pid)
                baseline = counts[0] if counts else 0     # new threads inherit, so [0] is the level
                if baseline > 0:
                    refused.append((p.pid, cw.C.ERROR_NOT_SUPPORTED))   # already suspended
                    continue
                self.api.suspend(p.pid)
            except OSError as e:
                if _gone(e):
                    continue                     # closed between scan and suspend
                refused.append((p.pid, _code(e)))
                continue
            except Exception:
                log.exception("unexpected failure suspending pid %s", p.pid)
                refused.append((p.pid, 0))
                continue
            done.append(p.pid)
            records.append(Record("suspend", p.pid, "running", "suspended", key=a.key))
        if done:
            self.undo.extend(records)
            self.settings.setdefault(a.key, {})["paused"] = True
        r = self._summary("Paused", a, done, refused)
        if r.ok:
            self.log(f"paused {a.label} ({len(done)} processes)")
        return r

    def resume(self, a: App) -> ActionResult:
        if a.kind == "self":
            return ActionResult(False, "Stillpoint does not resume itself.")
        pids = {p.pid for p in a.procs} | {a.root_pid}
        done: list[int] = []
        failed: list[str] = []
        for rec in [r for r in reversed(self.undo) if r.kind == "suspend" and r.pid in pids]:
            if not rec.undoable:
                continue                     # relaunched-paused: the user owns that, undo does not
            try:
                rec.revert(self.api)
            except OSError as e:
                failed.append(f"pid {rec.pid}: {_err(e)}")
                continue
            self.undo.remove(rec)
            done.append(rec.pid)
        if done:
            self.settings.setdefault(a.key, {}).pop("paused", None)
            self.log(f"resumed {a.label}")
        if done and not failed:
            return ActionResult(True, f"Resumed {a.label} ({len(done)} process{'es' if len(done) != 1 else ''}).")
        if done:
            return ActionResult(True, f"Resumed {a.label} partly: " + "; ".join(failed) + ".")
        if failed:
            return ActionResult(False, "Could not resume: " + "; ".join(failed) + ".")
        return ActionResult(False, f"{a.label} was not paused by Stillpoint.")

    def open_paused(self, a: App) -> ActionResult:
        """Relaunch an app suspended (CREATE_SUSPENDED + ResumeThread only on resume).

        Refuses when another instance of the exe is already running: with two instance trees
        for one key, `resume` could resume the wrong one, and an unsuspended leftover on a
        paused disk would fight the user.
        """
        if not a.exe or not os.path.isabs(a.exe) or not os.path.exists(a.exe):
            return ActionResult(False, f"Stillpoint does not know where {a.label} lives.")
        exe = os.path.basename(a.exe).lower()
        try:
            others = [p for p in self.api.processes() if p[2].lower() == exe]
        except OSError as e:
            return ActionResult(False, f"Could not list processes: {_err(e)}")
        if others:
            return ActionResult(False, f"{a.label} is still running. Close it first, then pause it.")
        try:
            pid = self.api.start_process([a.exe], prior=C.IDLE_PRIORITY_CLASS)
            self.api.suspend(pid)
        except OSError as e:
            return ActionResult(False, f"Could not start {a.label} paused: {_err(e)}")
        name = next((p[2] for p in self.api.processes() if p[0] == pid), os.path.basename(a.exe))
        self.undo.append(Record("suspend", pid, "running", "suspended", undoable=False,
                                   note="started paused", key=a.key))
        self.settings.setdefault(a.key, {})["paused"] = True
        self.log(f"started {a.label} paused")
        return ActionResult(True, f"{a.label} started paused. Use Resume when you need it.")

    # ───────────── never kill / reset ─────────────
    def never_kill(self, a: App, on: bool = True) -> ActionResult:
        """Windows analogue of oom_score_adj=-1000: protected from trims, EcoQoS off."""
        st = self.settings.setdefault(a.key, {})
        if on:
            st["never_kill"] = True
            st["protected"] = True
            for p in a.procs:
                try:
                    self.api.set_throttled(p.pid, False)
                except OSError:
                    pass
        else:
            st.pop("never_kill", None)
            st.pop("protected", None)
        self.log(f"{'marked' if on else 'unmarked'} {a.label} as never trimmed")
        return ActionResult(True, f"{a.label} is {'excluded from' if on else 'back in'} Stillpoint's targets.")

    def reset(self, a: App) -> ActionResult:
        """Back to normal: brake restored, protection dropped, suspension lifted."""
        self.unbrake(a)
        self.unprotect(a)
        if self.settings.get(a.key, {}).get("paused"):
            self.resume(a)
        self.settings.pop(a.key, None)
        self.brake_until.pop(a.key, None)
        self.log(f"returned {a.label} to normal")
        return ActionResult(True, f"{a.label} is back to normal.")

    # ───────────── undo ─────────────
    def undo_last(self) -> ActionResult:
        """Revert the newest change, exactly once, and drop it from the stack.

        The record always leaves the stack, even when the revert fails: a pid that closed
        between brake and undo can never be reverted, and keeping its record would make every
        later undo retry the same impossible call forever.
        """
        if not self.undo:
            return ActionResult(False, "Nothing to undo.")
        rec = self.undo[-1]
        if not rec.undoable:
            self.undo.pop()
            return ActionResult(True, f"Skipped: {rec.note or 'not reversible by hand'} "
                               f"(pid {rec.pid}); nothing else to undo for it.")
        try:
            rec.revert(self.api)
        except OSError as e:
            if not _gone(e):
                return ActionResult(False, f"Could not undo {rec.describe()}: {_err(e)}")
            # the process closed: the change died with it, so it counts as reverted
            self.log(f"pid {rec.pid} closed; {rec.kind} record dropped")
        self.undo.pop()
        self._forget(rec)
        if not self.undo:
            self._forget_stack()
        self.log(f"undid {rec.describe()}")
        return ActionResult(True, f"Undone: {rec.describe()}.")

    def undo_all(self) -> ActionResult:
        n = 0
        last = ActionResult(False, "Nothing to undo.")
        while self.undo:
            last = self.undo_last()
            if not last.ok:
                break
            n += 1
        if n:
            self._forget_stack()
            self.log(f"undid {n} changes")
            return ActionResult(True, f"Undone: {n} change{'s' if n != 1 else ''} back to the previous value.")
        return last

    def _forget_stack(self) -> None:
        """Settings that only exist because something was recorded: with an empty stack,
        nothing may claim an app is braked or protected, and no stale "before" value may be
        reused by the next action (it would restore a class from a past session of changes)."""
        self.settings.clear()
        self.brake_until.clear()

    def _forget(self, rec: Record) -> None:
        """Keep settings in sync with the stack so the UI does not advertise stale state."""
        for key, st in self.settings.items():
            if rec.kind == "suspend" and st.get("paused"):
                st.pop("paused", None)
            if rec.kind in ("priority", "throttle") and "brake" in st:
                still = any(r.pid == rec.pid and r.kind in ("priority", "throttle") for r in self.undo)
                if not still:
                    st.pop("brake", None)
                    self.brake_until.pop(key, None)

    def log(self, msg: str) -> None:
        self.actions_log.append((time.time(), msg))
        del self.actions_log[:-200]
