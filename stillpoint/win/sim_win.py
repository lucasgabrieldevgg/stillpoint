"""A simulated Win32 layer: the same small surface as `collector_win.Api`, no DLLs.

WHY: (1) `Manager(dry_run=True)` and the whole UI can be exercised on any OS, which is the
only way to develop this port without a Windows machine; (2) the tests drive the real
manager against this object, so every change is visible in `calls` and can be asserted.
It is deliberately not a mock of Win32: it models just the facts the port relies on
(process trees, priority classes, the EcoQoS flag, suspension counts, working sets that
EmptyWorkingSet can release) and refuses protected processes with Windows' own access-denied
error, so "skip, never crash" paths are exercised too.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .collector_win import C, NEVER_SUSPEND_PROCS, is_safe_name
from .manager_win import Manager

MB = 1 << 20
GB = 1 << 30
ACCESS_DENIED = C.ERROR_ACCESS_DENIED
INVALID_PARAMETER = 87


@dataclass
class SimProcess:
    pid: int
    ppid: int
    name: str
    path: str = ""
    description: str = ""
    working_set: int = 0
    private: int = 0
    priority: int = C.NORMAL_PRIORITY_CLASS
    throttled: bool = False
    suspend_count: int = 0
    protected: bool = False          # OpenProcess refuses it (system / protected process)
    window: bool = False             # owns a visible top-level window


class SimApi:
    """Deterministic stand-in for `collector_win.Api`. `calls` lists every state change."""

    def __init__(self, ecoqos: bool = True, foreground: int = 0) -> None:
        self.procs: dict[int, SimProcess] = {}
        self.calls: list[tuple] = []
        self.ecoqos = ecoqos
        self.suspend_supported = True
        self.foreground = foreground
        self.detached_children: list[int] = []
        self.started: list[list[str]] = []
        self.trim_release = 0.6          # fraction of the working set EmptyWorkingSet frees
        self._next = 5000
        self.add(4, 0, "System.exe", protected=True)
        self.add(900, 4, "csrss.exe", protected=True)
        self.add(1000, 4, "explorer.exe", protected=True)
        self.add(1100, 1000, "Stillpoint.exe", path=r"C:\Apps\Stillpoint\Stillpoint.exe")
        self.self_pid = 1100

    # ── setup helpers ─────────────────────────────────────────────────────────
    def add(self, pid: int, ppid: int, name: str, mbs: float = 0.0, *, description: str = "",
            path: str = "", priority: int = C.NORMAL_PRIORITY_CLASS, protected: bool = False,
            window: bool = False, throttled: bool = False) -> SimProcess:
        p = SimProcess(pid=pid, ppid=ppid, name=name, path=path or rf"C:\Program Files\{name}",
                       description=description, working_set=int(mbs * MB), private=int(mbs * 0.8) * MB,
                       priority=priority, protected=protected, window=window, throttled=throttled)
        self.procs[pid] = p
        return p

    def desktop(self) -> "SimApi":
        """A plausible desktop: an app with children, a heavy idle app, protected infra."""
        self.add(2000, 1000, "chrome.exe", 300, description="Google Chrome", window=True)
        self.add(2001, 2000, "chrome.exe", 120)
        self.add(2002, 2000, "chrome.exe", 90)
        self.add(3000, 1000, "steamwebhelper.exe", 800, description="Steam Web Helper")
        self.add(3001, 3000, "steam.exe", 200, description="Steam")
        self.add(4000, 1000, "svchost.exe", 60, protected=True)
        self.foreground = 2000
        return self

    # ── the Api surface (same names and shapes as collector_win.Api) ──────────
    def memory_status(self) -> dict:
        return {"load": 61, "total": 8 * GB, "avail": 3 * GB, "pf_total": 12 * GB, "pf_avail": 6 * GB}

    def performance_info(self) -> dict:
        return {"commit": 9 * GB, "limit": 12 * GB, "cache": int(1.5 * GB), "procs": len(self.procs)}

    def processes(self) -> list[tuple[int, int, str]]:
        return [(p.pid, p.ppid, p.name) for p in self.procs.values()]

    def process_entry(self, pid: int) -> tuple[str, int] | None:
        p = self.procs.get(pid)
        return (p.name, p.ppid) if p else None

    def open_process(self, pid: int, access: int = 0):
        p = self.procs.get(pid)
        if p is None:
            raise OSError(INVALID_PARAMETER, "invalid parameter", None, INVALID_PARAMETER)
        if p.protected:
            self.calls.append(("OpenProcess denied", pid))
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        self.calls.append(("OpenProcess", pid, access))
        return _SimHandle(p)

    def close(self, handle) -> None:
        self.calls.append(("CloseHandle", handle.proc.pid))

    def with_handle(self, pid: int, access: int = 0):
        return _SimCtx(self, pid, access)

    def memory_info(self, handle) -> dict:
        p = handle.proc
        return {"working_set": p.working_set, "private": p.private, "pagefile": p.private}

    def memory_info_pid(self, pid: int) -> dict:
        # Same observable contract as the real one (access denied for protected processes)
        # without the handle traffic: call assertions stay about what the manager changed.
        p = self.procs.get(pid)
        if p is None:
            raise OSError(INVALID_PARAMETER, "invalid parameter", None, INVALID_PARAMETER)
        if p.protected:
            self.calls.append(("OpenProcess denied", pid))
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        return {"working_set": p.working_set, "private": p.private, "pagefile": p.private}

    def kill(self, pid: int) -> None:
        """The user closed the app (Task Manager, its own X). Not part of the Api surface."""
        self.procs.pop(pid, None)

    def thread_suspend_counts(self, pid: int) -> list[int]:
        return [self.procs[pid].suspend_count]

    def exe_path(self, pid: int) -> str:
        return self.procs[pid].path

    def file_description(self, path: str) -> str:
        want = os.path.normcase(path)
        return next((p.description for p in self.procs.values()
                     if os.path.normcase(p.path) == want), "")

    def foreground_pid(self) -> int:
        return self.foreground

    def get_priority(self, handle) -> int:
        return handle.proc.priority

    def set_priority(self, handle, pc: int) -> None:
        p = handle.proc
        if p.protected:
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        p.priority = pc
        self.calls.append(("SetPriorityClass", p.pid, pc))

    def has_ecoqos(self) -> bool:
        return self.ecoqos

    def set_throttled(self, pid: int, state: bool) -> None:
        p = self.procs[pid]
        if p.protected:
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        p.throttled = state
        self.calls.append(("EcoQoS", pid, state))

    def empty_working_set(self, pid: int) -> int:
        p = self.procs.get(pid)
        if p is None:
            raise OSError(INVALID_PARAMETER, "invalid parameter", None, INVALID_PARAMETER)
        if p.protected:
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        released = int(p.working_set * self.trim_release)
        p.working_set -= released
        self.calls.append(("EmptyWorkingSet", pid, released))
        return released

    def suspend(self, pid: int) -> None:
        p = self.procs[pid]
        if p.protected:
            raise OSError(ACCESS_DENIED, "access denied", None, ACCESS_DENIED)
        if not self.suspend_supported:
            raise OSError(0xC0000002, "not implemented")
        p.suspend_count += 1
        self.calls.append(("NtSuspendProcess", pid))

    def resume(self, pid: int) -> None:
        p = self.procs[pid]
        if p.suspend_count <= 0:
            raise OSError(0xC000000D, "invalid parameter")
        p.suspend_count -= 1
        self.calls.append(("NtResumeProcess", pid))

    def owns_visible_window(self, pids, exclude=()) -> bool:
        from .collector_win import process_tree
        skip = set(exclude)
        tree = set().union(*(process_tree(p, self) for p in pids if p in self.procs)) if pids else set()
        tree -= skip
        return any(self.procs[p].window for p in tree if p in self.procs)

    def thread_ids(self, pid: int) -> list[int]:
        return [pid * 10 + i for i in range(3)] if pid in self.procs else []

    def start_process(self, argv, cwd=None, prior=None) -> int:
        self.started.append(list(argv))
        pid = self._next
        self._next += 1
        self.add(pid, self.self_pid, os.path.basename(argv[0]), 10, path=argv[0],
                 priority=prior or C.NORMAL_PRIORITY_CLASS)
        self.calls.append(("CreateProcess", pid))
        return pid

    def set_thread_priority(self, thread_id: int, pri: int) -> None:
        self.calls.append(("SetThreadPriority", thread_id, pri))

    def run_outside_ui(self, fn) -> None:
        fn()

    def manager(self, **kw) -> Manager:
        """A Manager on this simulation: dry_run stays False so `calls` records everything."""
        return Manager(api=self, **kw)

    # ── assertions helper ─────────────────────────────────────────────────────
    def calls_named(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]


def demo_api() -> "SimApi":
    """A believable desktop used by `app_win --demo`, so the UI can be reviewed anywhere."""
    api = SimApi(ecoqos=True)
    api.desktop()
    for pid, parent, name, mbs, desc in (
        (2100, 2000, "Code.exe", 420, "Visual Studio Code"),
        (2101, 2100, "node.exe", 260, "Node.js"),
        (2200, 1000, "Teams.exe", 380, "Microsoft Teams"),
        (2300, 1000, "msedge.exe", 300, "Microsoft Edge"),
        (2400, 1000, "WINWORD.EXE", 140, "Microsoft Word"),
    ):
        api.add(pid, parent, name, mbs, description=desc)
    return api


class _SimHandle:
    def __init__(self, proc: SimProcess) -> None:
        self.proc = proc


class _SimCtx:
    def __init__(self, api: SimApi, pid: int, access: int) -> None:
        self.api, self.pid, self.access = api, pid, access

    def __enter__(self) -> _SimHandle:
        return self.api.open_process(self.pid, self.access)

    def __exit__(self, *exc) -> bool:
        self.api.calls.append(("CloseHandle", self.pid))
        return False

