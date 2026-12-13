"""Measurement on Windows: global memory, app grouping, per-process working set and an
*estimated* pressure number.

Why the shape mirrors `stillpoint.collector` instead of inventing one: the rules in
`stillpoint.director` and the way the window thinks about the system are already proven on
Linux; copying the attribute names (`key`, `label`, `pids`, `mb`, `frozen`, `applied`,
`mem_psi.full_avg10`, `scan_ms`, ...) lets the port reuse the same mental model and lets a
reader diff the two files attribute by attribute.

Interface contract (what the Windows UI/director rely on):
  App.key                 stable identity, "pid:<id>" (root of the process tree) or "self:stillpoint"
  App.label               FileDescription of the root exe, else the exe name without ".exe"
  App.kind                app | system | self
  App.pids / App.procs    every process of the tree that could be measured
  App.mb                  working-set sum, in MB (NOT PSS: Windows has no private-share metric)
  App.frozen              True when the root process is suspended (checked via Thread32)
  App.controllable        False for safe-list apps: the manager refuses to change them
  App.applied             {"priority", "throttled", "frozen", "protected", "safe"}
  Snapshot.mem            MemInfo; total_kb/available_kb have the Linux names but MB units
  Snapshot.mem_psi.full_avg10   ESTIMATED pressure 0-100 (see `estimate_pressure`)
  Snapshot.scan_ms        wall time of the measurement cycle

Every Win32 call goes through the module-level `_api`, an `Api` built on first use. Tests
replace `mod._api` with a fake that has the same small surface, so no real DLLs exist here.
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from ctypes import wintypes

from .platform_check import is_windows

log = logging.getLogger(__name__)

MB = 1 << 20
UNLIMITED = 1 << 62


# ───────────────────────────── documented constants ─────────────────────────────
class C:
    """Win32 constants. Kept as plain ints so the fake layer needs no ctypes."""
    TH32CS_SNAPPROCESS = 0x00000002
    TH32CS_SNAPTHREAD = 0x00000004
    INVALID_HANDLE_VALUE = -1

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_SET_INFORMATION = 0x0200
    PROCESS_SUSPEND_RESUME = 0x0800

    CREATE_BREAKAWAY_FROM_JOB = 0x01000000   # detach from the shell job (WinExe apps own one)
    CREATE_SUSPENDED = 0x00000004
    CREATE_NO_WINDOW = 0x08000000
    THREAD_SUSPEND_RESUME = 0x0002

    IDLE_PRIORITY_CLASS = 0x00000040
    BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
    NORMAL_PRIORITY_CLASS = 0x00000020
    ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000

    ProcessPowerThrottling = 4
    ERROR_ALREADY_EXISTS = 183
    ERROR_ACCESS_DENIED = 5
    STILL_ACTIVE = 259
    ERROR_INSUFFICIENT_BUFFER = 122
    ERROR_NOT_SUPPORTED = 50
    ERROR_INVALID_PARAMETER = 87

    WT_EXECUTEINLONGTHREAD = 0x10            # worker may block: our work waits on locks


PRIORITY_NAMES = {
    0x40: "idle", 0x4000: "below normal", 0x20: "normal", 0x8000: "above normal",
    0x80: "high", 0x100: "realtime",
}

# Session infrastructure: never braked, suspended or trimmed, even by accident.
# Same role as `NUNCA_MEXER` in the Linux director.
SAFE_PROCS = frozenset({
    "system", "system idle process", "registry", "memory compression", "secure system",
    "smss", "csrss", "wininit", "winlogon", "services", "lsass", "svchost", "fontdrvhost",
    "dwm", "explorer", "sihost", "ctfmon", "audiodg", "spoolsv", "msmpeng", "nissrv",
    "searchindexer", "runtimebroker", "dllhost", "werfault", "textinputhost",
    "startmenuexperiencehost", "shellexperiencehost", "searchhost", "searchapp",
    "applicationframehost", "backgroundtaskhost", "lockapp", "conhost", "wudfhost",
    "taskhostw", "logonui", "userinit", "wlanext", "ngciso", "sgrmbroker", "msdtc",
})
SAFE_PREFIXES = ("stillpoint",)          # the manager itself, in every packaging we ship
# Shells and language hosts are not "apps": suspending them freezes a terminal or the tool
# that spawned the process (the Linux side excludes the same list from freezing).
# Electron/Chromium apps are left out on purpose: with no threads running against the renderer
# IPC they spin in a busy loop (power, unresponsiveness later) — the Linux notes found the
# same, so Stillpoint pauses neither here nor there.
NEVER_SUSPEND_PROCS = frozenset({
    "python.exe", "pythonw.exe", "node.exe", "powershell.exe", "pwsh.exe", "cmd.exe",
    "bash.exe", "wsl.exe", "conhost.exe", "openconsole.exe", "windowsterminal.exe",
    "wt.exe", "ssh.exe", "code.exe", "cursor.exe", "chrome.exe", "msedge.exe", "brave.exe",
    "firefox.exe", "opera.exe", "vivaldi.exe", "discord.exe", "slack.exe", "teams.exe",
    "ms-teams.exe", "electron.exe", "steam.exe", "steamwebhelper.exe", "spotify.exe",
})
SHELL_SESSION_PIDS = frozenset({0, 4})   # nothing worth showing, always skipped


def is_safe_name(name: str) -> bool:
    low = name.lower().removesuffix(".exe")
    return low in SAFE_PROCS or any(low.startswith(p) for p in SAFE_PREFIXES)


def is_safe_pid(pid: int, name: str) -> bool:
    """Safe by name, or one of the kernel shell session ids (0 = idle, 4 = System)."""
    """Per-process safety check used by the manager (it works with pids, not App objects)."""
    return pid in SHELL_SESSION_PIDS or is_safe_name(name)


def priority_name(pc: int) -> str:
    return PRIORITY_NAMES.get(pc, f"0x{pc:x}")


# ───────────────────────────── ctypes structures ─────────────────────────────
class MEMORYSTATUSEX(ctypes.Structure):
    """kernel32!MEMORYSTATUSEX (no handle; fields are the documented memory figures)."""
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


class PERFORMANCE_INFORMATION(ctypes.Structure):
    """psapi!PERFORMANCE_INFORMATION — gives the commit charge."""
    _fields_ = [("cb", wintypes.DWORD), ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t), ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t), ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t), ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t), ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t), ("HandleCount", wintypes.DWORD),
                ("ProcessCount", wintypes.DWORD), ("ThreadCount", wintypes.DWORD)]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    """psapi!PROCESS_MEMORY_COUNTERS_EX; we only read WorkingSetSize and PrivateUsage."""
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


class PROCESSENTRY32W(ctypes.Structure):
    """kernel32!PROCESSENTRY32W — pid, parent pid and exe name from a toolhelp snapshot."""
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


class THREADENTRY32(ctypes.Structure):
    """kernel32!THREADENTRY32 — used to tell whether a process is really suspended."""
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wintypes.DWORD)]


class PROC_POWER_THROTTLING_STATE(ctypes.Structure):
    """PROC_POWER_THROTTLING_STATE (documented in Win10 1709+ SDK headers)."""
    _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                ("StateMask", wintypes.ULONG)]


class STARTUPINFOW(ctypes.Structure):
    """kernel32!STARTUPINFOW, needed by CreateProcessW (we launch with a suspended thread)."""
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    """kernel32!PROCESS_INFORMATION."""
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


# ───────────────────────────── the Win32 surface ─────────────────────────────

class Api:
    """Thin wrapper over kernel32 / psapi / ntdll / user32 / version.

    WHY a class with tiny methods: one attribute per Win32 call the port relies on, so a
    fake can be dropped in wholesale (`module._api = FakeApi()`) and every call the code
    makes stays visible in one file. Calls that need a process handle are routed through
    `with_handle`, which centralises OpenProcess/CloseHandle pairing.
    """

    def __init__(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32 = k32
        # K32GetProcessMemoryInfo lives in kernel32 on Win7+; psapi is the documented alias.
        self.psapi = k32 if hasattr(k32, "K32GetProcessMemoryInfo") else ctypes.WinDLL("psapi")
        self.ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.version = ctypes.WinDLL("version", use_last_error=True)
        self._declare()
        self.get_current_process_id = k32.GetCurrentProcessId
        self.get_current_process_id.restype = wintypes.DWORD
        try:
            self._jobs = [self.open_job_for_current_process()]
        except OSError:
            self._jobs = []                 # run outside a job: breakaway is then moot
        self.detached_children: list[int] = []   # pids started with CREATE_BREAKAWAY_FROM_JOB
        self._callbacks: list = []              # keep WINFUNCTYPE objects alive

    @property
    def in_job(self) -> bool:
        return bool(self._jobs)

    def _declare(self) -> None:
        """Set argtypes/restypes once: wrong HANDLE widths truncate on 64-bit Python."""
        P = ctypes.c_void_p
        k, n, u, v = self.kernel32, self.ntdll, self.user32, self.version
        self.GlobalMemoryStatusEx = k.GlobalMemoryStatusEx
        self.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
        self.GlobalMemoryStatusEx.restype = wintypes.BOOL

        self.CreateToolhelp32Snapshot = k.CreateToolhelp32Snapshot
        self.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        self.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        self.Process32FirstW = k.Process32FirstW
        self.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        self.Process32FirstW.restype = wintypes.BOOL
        self.Process32NextW = k.Process32NextW
        self.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        self.Process32NextW.restype = wintypes.BOOL
        self.Thread32First = k.Thread32First
        self.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
        self.Thread32First.restype = wintypes.BOOL
        self.Thread32Next = k.Thread32Next
        self.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
        self.Thread32Next.restype = wintypes.BOOL

        self.OpenProcess = k.OpenProcess
        self.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.OpenProcess.restype = wintypes.HANDLE
        self.CloseHandle = k.CloseHandle
        self.CloseHandle.argtypes = [wintypes.HANDLE]
        self.CloseHandle.restype = wintypes.BOOL
        self.GetExitCodeProcess = k.GetExitCodeProcess
        self.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.GetExitCodeProcess.restype = wintypes.BOOL
        self.QueryFullProcessImageNameW = k.QueryFullProcessImageNameW
        self.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, P,
                                                    ctypes.POINTER(wintypes.DWORD)]
        self.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.CreateMutexW = k.CreateMutexW
        self.CreateMutexW.argtypes = [P, wintypes.BOOL, P]
        self.CreateMutexW.restype = wintypes.HANDLE
        self.WaitForSingleObject = k.WaitForSingleObject
        self.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.WaitForSingleObject.restype = wintypes.DWORD
        self.CreateEventW = k.CreateEventW
        self.CreateEventW.argtypes = [P, wintypes.BOOL, wintypes.BOOL, P]
        self.CreateEventW.restype = wintypes.HANDLE
        self.SetEvent = k.SetEvent
        self.SetEvent.argtypes = [wintypes.HANDLE]
        self.SetEvent.restype = wintypes.BOOL
        self.CreateThread = k.CreateThread
        self.CreateThread.argtypes = [P, ctypes.c_size_t, P, P, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD)]
        self.CreateThread.restype = wintypes.HANDLE
        self.GetCurrentProcess = k.GetCurrentProcess
        self.GetCurrentProcess.restype = wintypes.HANDLE
        self.CreateProcessW = k.CreateProcessW
        self.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, P, P, wintypes.BOOL,
                                        wintypes.DWORD, P, wintypes.LPCWSTR,
                                        ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
        self.CreateProcessW.restype = wintypes.BOOL
        self._snapshot = self._make_snapshot(k)
        self.IsProcessInJob = k.IsProcessInJob
        self.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                        ctypes.POINTER(wintypes.BOOL)]
        self.IsProcessInJob.restype = wintypes.BOOL

        self.K32GetProcessMemoryInfo = self.psapi.K32GetProcessMemoryInfo
        self.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
                                                 wintypes.DWORD]
        self.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        self.GetPerformanceInfo = self.psapi.GetPerformanceInfo
        self.GetPerformanceInfo.argtypes = [ctypes.POINTER(PERFORMANCE_INFORMATION), wintypes.DWORD]
        self.GetPerformanceInfo.restype = wintypes.BOOL
        self.EmptyWorkingSet = self.psapi.EmptyWorkingSet
        self.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        self.EmptyWorkingSet.restype = wintypes.BOOL

        self.GetPriorityClass = k.GetPriorityClass
        self.GetPriorityClass.argtypes = [wintypes.HANDLE]
        self.GetPriorityClass.restype = wintypes.DWORD
        self.SetPriorityClass = k.SetPriorityClass
        self.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.SetPriorityClass.restype = wintypes.BOOL
        self.SetProcessInformation = k.SetProcessInformation
        self.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, P, wintypes.DWORD]
        self.SetProcessInformation.restype = wintypes.BOOL
        self.SetThreadPriority = k.SetThreadPriority
        self.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        self.SetThreadPriority.restype = wintypes.BOOL

        # NTSTATUS is 32 bits and unsigned in ctypes' view; declared signed so `rc < 0` is
        # the documented "failure" test (0x80000000+ statuses come back negative).
        self.NtSuspendProcess = n.NtSuspendProcess
        self.NtSuspendProcess.argtypes = [wintypes.HANDLE]
        self.NtSuspendProcess.restype = ctypes.c_int32
        self.NtResumeProcess = n.NtResumeProcess
        self.NtResumeProcess.argtypes = [wintypes.HANDLE]
        self.NtResumeProcess.restype = ctypes.c_int32

        self.GetForegroundWindow = u.GetForegroundWindow
        self.GetForegroundWindow.restype = wintypes.HWND
        self.GetWindowThreadProcessId = u.GetWindowThreadProcessId
        self.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.IsWindowVisible = u.IsWindowVisible
        self.IsWindowVisible.argtypes = [wintypes.HWND]
        self.IsWindowVisible.restype = wintypes.BOOL
        self.IsIconic = u.IsIconic
        self.IsIconic.argtypes = [wintypes.HWND]
        self.IsIconic.restype = wintypes.BOOL
        self.IsWindow = u.IsWindow
        self.IsWindow.argtypes = [wintypes.HWND]
        self.IsWindow.restype = wintypes.BOOL
        self.SetForegroundWindow = u.SetForegroundWindow
        self.SetForegroundWindow.argtypes = [wintypes.HWND]
        self.SetForegroundWindow.restype = wintypes.BOOL
        self.ShowWindow = u.ShowWindow
        self.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.ShowWindow.restype = wintypes.BOOL
        self.SW_RESTORE = 9
        self.EnumWindows = u.EnumWindows
        self.EnumWindows.restype = wintypes.BOOL
        self.GetWindowLongPtrW = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
        self.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        self.EnumThreadWindows = u.EnumThreadWindows
        self.EnumThreadWindows.restype = wintypes.BOOL
        # Late-bound kernel32 calls: no argtypes means pointer-sized returns and HANDLE
        # arguments are marshalled as plain ints, which is wrong on 64-bit Python.
        self.ResumeThread = k.ResumeThread
        self.ResumeThread.argtypes = [wintypes.HANDLE]
        self.ResumeThread.restype = wintypes.DWORD
        self.OpenThread = k.OpenThread
        self.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.OpenThread.restype = wintypes.HANDLE
        self.OpenMutexW = k.OpenMutexW
        self.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        self.OpenMutexW.restype = wintypes.HANDLE
        self.OpenEventW = k.OpenEventW
        self.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        self.OpenEventW.restype = wintypes.HANDLE
        self.CreateJobObjectW = k.CreateJobObjectW
        self.CreateJobObjectW.argtypes = [P, wintypes.LPCWSTR]
        self.CreateJobObjectW.restype = wintypes.HANDLE
        self.QueryInformationJobObject = k.QueryInformationJobObject
        self.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, P,
                                                   wintypes.DWORD, P]
        self.QueryInformationJobObject.restype = wintypes.BOOL
        self.GW_OWNER = -8
        self.GA_ROOTOWNER = 3
        self._WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self._THREADENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.EnumWindows.argtypes = [self._WNDENUMPROC, wintypes.LPARAM]
        self.EnumThreadWindows.argtypes = [wintypes.DWORD, self._THREADENUMPROC, wintypes.LPARAM]
        self.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]

        self.GetFileVersionInfoSizeW = v.GetFileVersionInfoSizeW
        self.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, wintypes.LPDWORD]
        self.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        self.GetFileVersionInfoW = v.GetFileVersionInfoW
        self.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, P]
        self.GetFileVersionInfoW.restype = wintypes.BOOL
        self.VerQueryValueW = v.VerQueryValueW
        self.VerQueryValueW.argtypes = [P, wintypes.LPCWSTR, ctypes.POINTER(P),
                                        ctypes.POINTER(wintypes.UINT)]
        self.VerQueryValueW.restype = wintypes.BOOL

    @staticmethod
    def _make_snapshot(k):
        def take(flags: int):
            snap = k.CreateToolhelp32Snapshot(flags, 0)
            # INVALID_HANDLE_VALUE is -1, i.e. all bits set as a HANDLE.
            if not snap or (snap & 0xFFFFFFFFFFFFFFFF) == 0xFFFFFFFFFFFFFFFF:
                raise OSError(ctypes.get_last_error() if is_windows() else 0, "CreateToolhelp32Snapshot failed")
            return snap
        return take

    # ── handles ────────────────────────────────────────────────────────────────
    def last_error(self) -> int:
        return ctypes.get_last_error() if is_windows() else 0

    def open_process(self, pid: int, access: int = 0):
        """Raise OSError on failure: callers must skip what they cannot open, never crash."""
        access = access or (C.PROCESS_QUERY_LIMITED_INFORMATION | C.PROCESS_VM_READ)
        h = self.OpenProcess(access, False, int(pid))
        if not h:
            raise OSError(self.last_error(), f"OpenProcess({pid}) failed")
        return h

    def close(self, handle) -> None:
        self.CloseHandle(handle)

    def with_handle(self, pid: int, access: int):
        """Context manager so OpenProcess/CloseHandle are always paired."""
        return _Handle(self, pid, access)

    def open_job_for_current_process(self):
        """Open the job the shell put this process in (Windows *Terminal* does this).

        WHY: with CREATE_BREAKAWAY_FROM_JOB we start children outside that job. Windows
        Terminal kills every process of a tab when it closes, but silently ignores the
        breakaway request for job members, so a pausable app would die with its terminal.
        """
        job = self.CreateJobObjectW(None, None)
        inst = self.IsProcessInJob                      # typed once in _declare()
        inside = wintypes.BOOL()
        if not inst(self.GetCurrentProcess(), job, ctypes.byref(inside)):
            raise OSError(self.last_error(), "IsProcessInJob failed")
        return job

    # ── reads (raise OSError only on real failures; callers skip and carry on) ──
    def memory_status(self) -> dict:
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(m)
        if not self.GlobalMemoryStatusEx(ctypes.byref(m)):
            raise OSError(self.last_error(), "GlobalMemoryStatusEx failed")
        return {"load": m.dwMemoryLoad, "total": m.ullTotalPhys, "avail": m.ullAvailPhys,
                "pf_total": m.ullTotalPageFile, "pf_avail": m.ullAvailPageFile}

    def performance_info(self) -> dict | None:
        """Commit charge; returns None when the call is unavailable or fails."""
        try:
            info = PERFORMANCE_INFORMATION()
            info.cb = ctypes.sizeof(info)
            if not self.GetPerformanceInfo(ctypes.byref(info), info.cb) or not info.PageSize:
                return None
            page = info.PageSize
            return {"commit": info.CommitTotal * page, "limit": info.CommitLimit * page,
                    "cache": info.SystemCache * page, "procs": int(info.ProcessCount)}
        except (OSError, AttributeError):
            return None

    def memory_info(self, handle) -> dict:
        """(working_set, private, pagefile) in bytes, for an already-open PROCESS handle."""
        mc = PROCESS_MEMORY_COUNTERS_EX()
        mc.cb = ctypes.sizeof(mc)
        if not self.K32GetProcessMemoryInfo(handle, ctypes.byref(mc), mc.cb):
            raise OSError(self.last_error(), "GetProcessMemoryInfo failed")
        return {"working_set": int(mc.WorkingSetSize), "private": int(mc.PrivateUsage),
                "pagefile": int(mc.PagefileUsage)}

    def memory_info_pid(self, pid: int) -> dict:
        """memory_info for a pid: opens with QUERY_LIMITED_INFORMATION | VM_READ, closes."""
        with self.with_handle(int(pid)) as h:
            return self.memory_info(h)

    def process_entry(self, pid: int) -> tuple[str, int] | None:
        """(exe name, parent pid) without PROCESS_VM_READ: the light path for grouping."""
        snap = self._snapshot(C.TH32CS_SNAPPROCESS)
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = self.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.th32ProcessID == pid:
                    return entry.szExeFile, int(entry.th32ParentProcessID)
                ok = self.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self.close(snap)
        return None

    def processes(self) -> list[tuple[int, int, str]]:
        """[(pid, ppid, exe name)] from one CreateToolhelp32Snapshot."""
        out = []
        snap = self._snapshot(C.TH32CS_SNAPPROCESS)
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = self.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile))
                ok = self.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self.close(snap)
        return out

    def thread_suspend_counts(self, pid: int) -> list[int]:
        """GetThreadInformation(ThreadSuspendCount) per thread; [] when unsupported/denied."""
        k = self.kernel32
        if not hasattr(k, "GetThreadInformation"):
            return []
        counts = []
        snap = self._snapshot(C.TH32CS_SNAPTHREAD)
        try:
            te = THREADENTRY32()
            te.dwSize = ctypes.sizeof(te)
            ok = self.Thread32First(snap, ctypes.byref(te))
            while ok:
                if te.th32OwnerProcessID == pid:
                    th = self.OpenThread(0x0040, False, te.th32ThreadID)   # THREAD_QUERY_LIMITED_INFORMATION
                    if th:
                        cnt = wintypes.ULONG()
                        if k.GetThreadInformation(th, 1, ctypes.byref(cnt), ctypes.sizeof(cnt)):
                            counts.append(int(cnt.value))
                        self.close(th)
                ok = self.Thread32Next(snap, ctypes.byref(te))
        finally:
            self.close(snap)
        return counts

    def exe_path(self, pid: int) -> str:
        with self.with_handle(pid, C.PROCESS_QUERY_LIMITED_INFORMATION) as h:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not self.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                raise OSError(self.last_error(), f"QueryFullProcessImageNameW({pid}) failed")
            return buf.value

    def file_description(self, path: str) -> str:
        """Version resource FileDescription, e.g. 'Google Chrome'. Empty when absent."""
        if not path:
            return ""
        dummy = wintypes.DWORD()
        size = self.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not self.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        ptr, n = ctypes.c_void_p(), wintypes.UINT()
        # The translation table tells us which language to ask for; [0] is the neutral one.
        if not self.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(n)) or n.value < 4:
            return ""
        lang, cp = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD))[0], \
            ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD))[1]
        query = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileDescription"
        ptr2 = ctypes.c_void_p()
        if self.VerQueryValueW(buf, query, ctypes.byref(ptr2), ctypes.byref(n)) and ptr2.value:
            return (ctypes.c_wchar_p * 1).from_address(ptr2.value)[0].strip()
        return ""

    def visible_windows(self) -> list[tuple[int, int, int, bool]]:
        """(hwnd, pid, owner pid, visible) for every top-level window.

        WHY the owner and not the pid: a UWP app's window belongs to ApplicationFrameHost,
        not to the app, so "does this app own a window" is answered through the owner chain
        (GA_ROOTOWNER) as well as the pid.
        """
        out: list[tuple[int, int, int, bool]] = []

        def cb(hwnd, _lparam) -> bool:
            owner = int(self.GetWindowLongPtrW(hwnd, -8) or 0)
            pid = wintypes.DWORD()
            self.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append((int(hwnd or 0), int(pid.value), owner, bool(self.IsWindowVisible(hwnd))))
            return True

        fn = self._WNDENUMPROC(cb)
        self.EnumWindows(fn, 0)
        return out

    def owns_visible_window(self, pids, exclude=()) -> bool:
        """True if any pid in `pids` owns a visible top-level window (owner chain included)."""
        from .collector_win import process_tree  # local: same module, avoids a cycle at import time
        skip = set(exclude)
        procs = {p for p in pids if p not in skip}
        if not procs:
            return False
        tree = {p for p in procs if p}
        for p in procs:
            tree.update(process_tree(p, self))
        for _hwnd, pid, owner, visible in self.visible_windows():
            if not visible:
                continue
            if pid in tree or owner in tree:
                return True
        return False

    def thread_ids(self, pid: int) -> list[int]:
        """Thread ids of one process (diagnostics only; manager never changes threads)."""
        ids, snap = [], self._snapshot(C.TH32CS_SNAPTHREAD)
        try:
            te = THREADENTRY32()
            te.dwSize = ctypes.sizeof(te)
            ok = self.Thread32First(snap, ctypes.byref(te))
            while ok:
                if te.th32OwnerProcessID == pid:
                    ids.append(int(te.th32ThreadID))
                ok = self.Thread32Next(snap, ctypes.byref(te))
        finally:
            self.close(snap)
        return ids

    def foreground_pid(self) -> int:
        hwnd = self.GetForegroundWindow()
        if not hwnd:
            return 0
        pid = wintypes.DWORD()
        self.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    # ── writes (raise OSError on failure) ─────────────────────────────────────
    def get_priority(self, handle) -> int:
        return int(self.GetPriorityClass(handle))

    def set_priority(self, handle, pc: int) -> None:
        if not self.SetPriorityClass(handle, pc):
            raise OSError(self.last_error(), "SetPriorityClass failed")

    def _throttle(self, handle, state: bool) -> None:
        st = PROC_POWER_THROTTLING_STATE()
        st.Version = 1                                   # PROC_POWER_THROTTLING_CURRENT_VERSION
        st.ControlMask = 1                               # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
        st.StateMask = 1 if state else 0
        if not self.SetProcessInformation(handle, C.ProcessPowerThrottling, ctypes.byref(st),
                                          ctypes.sizeof(st)):
            raise OSError(self.last_error(), "SetProcessInformation(PowerThrottling) failed")

    def has_ecoqos(self) -> bool:
        """Probe once: EcoQoS is Win10 1607+ only and can be policy-disabled (~30% of PCs)."""
        try:
            with self.with_handle(self.get_current_process_id(), C.PROCESS_SET_INFORMATION) as h:
                self._throttle(h, False)                 # off: we were never throttled
            return True
        except OSError:
            return False

    def set_throttled(self, pid: int, state: bool) -> None:
        with self.with_handle(pid, C.PROCESS_SET_INFORMATION) as h:
            self._throttle(h, state)

    def empty_working_set(self, pid: int) -> int:
        """Trim, then report how many bytes were actually released."""
        before = self.memory_info_pid(pid)["working_set"]
        with self.with_handle(pid, C.PROCESS_QUERY_LIMITED_INFORMATION | C.PROCESS_SET_QUOTA) as h:
            if not self.EmptyWorkingSet(h):
                raise OSError(self.last_error(), "EmptyWorkingSet failed")
        return max(0, before - self.memory_info_pid(pid)["working_set"])

    def suspend(self, pid: int) -> None:
        with self.with_handle(pid, C.PROCESS_SUSPEND_RESUME) as h:
            rc = self.NtSuspendProcess(h)
        if rc < 0:
            # no winerror: NTSTATUS is not a Win32 error, so the manager reads status in args[0]
            raise OSError(ctypes.c_uint32(rc).value, f"NtSuspendProcess({pid}) failed")

    def resume(self, pid: int) -> None:
        with self.with_handle(pid, C.PROCESS_SUSPEND_RESUME) as h:
            rc = self.NtResumeProcess(h)
        if rc < 0:
            raise OSError(ctypes.c_uint32(rc).value, f"NtResumeProcess({pid}) failed")

    def start_process(self, argv: list[str], cwd: str | None = None, prior: int | None = None) -> int:
        """CreateProcessW + ResumeThread, because Popen gives us no suspended handle."""
        cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
        si, pi = STARTUPINFOW(), PROCESS_INFORMATION()
        si.cb = ctypes.sizeof(si)
        flags = C.CREATE_SUSPENDED | C.CREATE_NO_WINDOW
        if prior is not None:
            flags |= prior & C.IDLE_PRIORITY_CLASS    # children of an idle app start idle too
        tracked = False
        if self._jobs:
            flags |= C.CREATE_BREAKAWAY_FROM_JOB
            tracked = True
        ok = self.CreateProcessW(None, cmd, None, None, False, flags, None, cwd,
                                 ctypes.byref(si), ctypes.byref(pi))
        if not ok and tracked:
            # The shell ignores breakaway and start would fail inside the job: retry without.
            flags &= ~C.CREATE_BREAKAWAY_FROM_JOB
            tracked = False
            ok = self.CreateProcessW(None, cmd, None, None, False, flags, None, cwd,
                                     ctypes.byref(si), ctypes.byref(pi))
        if not ok:
            raise OSError(self.last_error(), "CreateProcessW failed")
        try:
            # The primary thread starts suspended; without ResumeThread it never runs.
            if self.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                raise OSError(self.last_error(), "ResumeThread failed")
        finally:
            self.close(pi.hThread)
            self.close(pi.hProcess)
        pid = int(pi.dwProcessId)
        if tracked:
            self.detached_children.append(pid)
        return pid

    def set_thread_priority(self, thread_id: int, pri: int) -> None:
        th = self.OpenThread(C.THREAD_SUSPEND_RESUME, False, thread_id)
        if not th:
            raise OSError(self.last_error(), f"OpenThread({thread_id}) failed")
        try:
            if not self.SetThreadPriority(th, pri):
                raise OSError(self.last_error(), "SetThreadPriority failed")
        finally:
            self.close(th)

    # ── app-wide windows: self-instance lock and wake-up ──────────────────────
    def instance_lock(self, name: str, create: bool) -> bool:
        """Named mutex. create=True: True if we are the first instance.
        create=False: True if an instance with this name exists somewhere."""
        self._mutexes = getattr(self, "_mutexes", {})
        if create:
            h = self.CreateMutexW(None, False, name)
            if not h:
                raise OSError(self.last_error(), "CreateMutexW failed")
            if self.last_error() == C.ERROR_ALREADY_EXISTS:
                self.close(h)
                return False
            self._mutexes[name] = h
            return True
        h = self.OpenMutexW(0x00100000, False, name)             # SYNCHRONIZE
        if not h:
            return False
        self.close(h)
        return True

    def signal_wake(self, name: str) -> None:
        """Named event: a second launch pokes the running instance to show its window."""
        h = self.OpenEventW(0x0002, False, name)                 # EVENT_MODIFY_STATE
        if h:
            self.SetEvent(h)
            self.close(h)

    def wait_wake(self, name: str, seconds: float) -> None:
        h = self.CreateEventW(None, False, False, name)
        if not h:
            return
        try:
            self.WaitForSingleObject(h, int(seconds * 1000))
        finally:
            self.close(h)

    def run_outside_ui(self, fn) -> None:
        """Run fn on a worker thread that may block.

        WHY not threading.Thread: obeying EcoQoS low-QoS hints steals ~50% of each core from
        every thread of the process, *and the QoS is inherited by the threads of any process
        created inside*, so a suspended-and-resumed app started from a throttled Python thread
        would start with half speed. Win32 lets us run fn on an idle worker with no QoS hint.
        """
        def start(_param):
            fn()
            return 0

        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p)
        cb = cb_type(start)
        queue = self.kernel32.QueueUserWorkItem
        queue.argtypes = [cb_type, ctypes.c_void_p, wintypes.ULONG]
        queue.restype = wintypes.BOOL
        # Never drop a callback while its worker may still call it: that is a hard crash.
        # Keep every one of them for the life of the Api object.
        self._callbacks.append(cb)
        if not queue(cb, None, C.WT_EXECUTEINLONGTHREAD):
            raise OSError(self.last_error(), "QueueUserWorkItem failed")


class _Handle:
    """Context manager: open a process handle, always close it."""

    def __init__(self, api: Api, pid: int, access: int) -> None:
        self.api, self.pid, self.access, self.h = api, pid, access, None

    def __enter__(self):
        self.h = self.api.open_process(self.pid, self.access)
        return self.h

    def __exit__(self, *exc) -> bool:
        self.api.close(self.h)
        return False


_api: Api | None = None


def api() -> Api:
    """Lazy singleton. Tests replace this module's `_api` before anything else touches it."""
    global _api
    if _api is None:
        if not is_windows():
            raise OSError(f"Win32 API unavailable on {sys.platform}")
        _api = Api()
    return _api


# ───────────────────────────── data ─────────────────────────────

@dataclass
class ProcessInfo:
    """Mirrors stillpoint.collector.ProcessInfo; `name` is the exe name, `mb` the working set."""
    pid: int
    name: str
    working_set: int = 0          # bytes
    private: int = 0              # bytes, commit charge of this process
    oom_score_adj: int = 0        # kept for contract parity; unused on Windows

    @property
    def mb(self) -> float:
        return self.working_set / MB


@dataclass
class App:
    """One app = a root process plus its descendants (same idea as the Linux grouping)."""
    key: str
    label: str
    kind: str = "app"                     # app | system | self
    pids: list[int] = field(default_factory=list)
    procs: list[ProcessInfo] = field(default_factory=list)
    root_pid: int = 0
    exe: str = ""
    applied: dict = field(default_factory=dict)

    @property
    def controllable(self) -> bool:
        """Measurable AND not in the safe list: only these get manager actions."""
        return bool(self.pids) and not self.applied.get("safe")

    @property
    def mb(self) -> float:
        return sum(p.working_set for p in self.procs) / MB

    @property
    def frozen(self) -> bool:
        return bool(self.applied.get("frozen"))

    @property
    def cgroups(self) -> list[str]:
        """The Linux manager controls apps through cgroups; Windows has none."""
        return []


@dataclass
class MemInfo:
    """Mirrors the Linux MemInfo names, but values are MB (and total_kb is not kB: on
    Windows the natural unit for the UI is MB, so `used_kb / 1024` reads like Linux)."""
    total_kb: int = 0          # MB despite the name: contract parity with stillpoint.collector
    available_kb: int = 0
    free_kb: int = 0
    swap_total_kb: int = 0     # page file size minus physical: the "swap" of Windows
    swap_free_kb: int = 0
    zram_used_kb: int = 0
    commit_bytes: int = 0
    commit_limit_bytes: int = 0
    load_pct: float = 0.0

    @property
    def used_kb(self) -> int:
        return max(0, self.total_kb - self.available_kb)

    @property
    def used_pct(self) -> float:
        return 100.0 * self.used_kb / self.total_kb if self.total_kb else 0.0

    @property
    def swap_used_kb(self) -> int:
        return max(0, self.swap_total_kb - self.swap_free_kb)

    @property
    def swap_pct(self) -> float:
        return 100.0 * self.swap_used_kb / self.swap_total_kb if self.swap_total_kb else 0.0

    @property
    def commit_ratio(self) -> float:
        return self.commit_bytes / self.commit_limit_bytes if self.commit_limit_bytes else 0.0


@dataclass
class PSI:
    """Windows has no PSI. `full_avg10` carries the estimated pressure so the director and
    the gauge can keep the Linux vocabulary; the other fields are kept for parity."""
    some_avg10: float = 0.0
    some_avg60: float = 0.0
    full_avg10: float = 0.0
    full_avg60: float = 0.0
    estimated: bool = True


@dataclass
class Snapshot:
    t: float
    mem: MemInfo
    mem_psi: PSI
    io_psi: PSI
    cpu_psi: PSI
    apps: list[App]
    swappiness: int = 0            # no vm.swappiness on Windows
    page_cluster: int = 0
    scan_ms: float = 0.0
    foreground_pid: int = 0
    foreground_key: str = ""
    commit_ratio: float = 0.0


# ───────────────────────────── pressure heuristic ─────────────────────────────

def estimate_pressure(load_pct: float, commit_ratio: float, swap_pct: float) -> float:
    """0-100 "how close to choking", ESTIMATED — Windows exposes no PSI equivalent.

    WHY these three and these weights: on Windows the two ways a machine "chokes" are
    (a) physical pages exhausted and the standby list being trimmed, visible as memory load,
    (b) the commit limit (RAM + page file) being approached, which ends in hard allocation
    failures, and (c) the page file doing real I/O, which is the disk-bound stall PSI would
    have shown. Load alone is misleading (a healthy box with a full file cache sits at 80%),
    so load only starts counting past 50% and saturates softly; commit and swap start at 40%
    and 10% respectively. Weights sum to 1.0. The curve is monotonic and linear in pieces so
    the result is easy to explain in the UI and to reason about in tests.
    """
    def ramp(v: float, lo: float) -> float:
        return max(0.0, min(1.0, (v - lo) / (1.0 - lo)))

    p = (0.40 * ramp(load_pct / 100.0, 0.50)
         + 0.35 * ramp(commit_ratio, 0.40)
         + 0.25 * ramp(swap_pct / 100.0, 0.10))
    return round(100.0 * p, 1)


# ───────────────────────────── reads ─────────────────────────────

def meminfo(a: Api | None = None) -> MemInfo:
    api = a or globals()["api"]()
    st = api.memory_status()
    perf = api.performance_info() or {}
    total = st["total"] / MB
    pf_total = max(0.0, (st["pf_total"] - st["total"]) / MB)   # page file proper
    pf_avail = max(0.0, (st["pf_avail"] - st["avail"]) / MB)
    return MemInfo(
        total_kb=int(total), available_kb=int(st["avail"] / MB), free_kb=int(st["avail"] / MB),
        swap_total_kb=int(pf_total), swap_free_kb=int(pf_avail),
        commit_bytes=int(perf.get("commit", 0)), commit_limit_bytes=int(perf.get("limit", 0)),
        load_pct=float(st["load"]),
    )


def pressure_of(m: MemInfo) -> float:
    return estimate_pressure(m.load_pct, m.commit_ratio, m.swap_pct)


def _desc_cache() -> dict[str, str]:
    cache = getattr(_desc_cache, "cache", None)
    if cache is None:
        cache = _desc_cache.cache = {}      # type: ignore[attr-defined]
    return cache


def _basename(path: str) -> str:
    """Works for Windows paths on any OS: tests (and dry runs) run off Windows too."""
    return path.replace(chr(92), "/").rsplit("/", 1)[-1]


def label_for(exe_name: str, exe_path: str = "", a: Api | None = None) -> str:
    """FileDescription ('Google Chrome') else the exe name without '.exe'."""
    api = a or globals()["api"]()
    path = exe_path
    if not path:
        return exe_name.removesuffix(".exe") or exe_name
    cache = _desc_cache()
    if path not in cache:
        try:
            cache[path] = api.file_description(path)
        except OSError:
            cache[path] = ""
    return cache[path] or _basename(path).removesuffix(".exe")


def foreground_pid(a: Api | None = None) -> int:
    api = a or globals()["api"]()
    try:
        return api.foreground_pid()
    except OSError:
        return 0


def process_tree(pid: int, a: Api | None = None) -> list[int]:
    """pid plus every descendant, from one toolhelp snapshot (cheap, no VM_READ)."""
    api = a or globals()["api"]()
    children: dict[int, list[int]] = {}
    for p, ppid, _name in api.processes():
        children.setdefault(ppid, []).append(p)
    out, todo = [], [int(pid)]
    while todo:
        cur = todo.pop()
        if cur in out:
            continue
        out.append(cur)
        todo.extend(children.get(cur, []))
    return out


class Tree:
    """Grouping of one toolhelp snapshot: "an app and all of its child processes".

    WHY the top-most ancestor and not the immediate parent: a browser's tabs and renderers
    hang under one root, and showing each renderer separately is the per-process noise the
    Linux side removes. Two Windows-specific limits are handled here:
      * PPIDs are not a durable link (a parent may exit and its pid be reused), so only
        parents present in the same snapshot are followed;
      * session processes (explorer, svchost, ...) parent unrelated apps for everybody, so a
        safe-listed ancestor is a boundary, never part of an app;
      * a non-safe process that starts `hub_min` distinct exes is a launcher (Steam, a
        terminal), not the app itself, so it is a boundary too.
    """

    def __init__(self, entries: list[tuple[int, int, str]], hub_min: int = 4) -> None:
        self.names = {pid: name for pid, _ppid, name in entries}
        self.ppid_of = {pid: ppid for pid, ppid, _name in entries}
        self.children: dict[int, list[int]] = {}
        for pid, ppid, _name in entries:
            self.children.setdefault(ppid, []).append(pid)
        self.hub_min = hub_min
        self._hubs: dict[int, bool] = {}

    def descendants(self, root: int) -> list[int]:
        out, todo = [], [root]
        while todo:
            cur = todo.pop()
            out.append(cur)
            todo.extend(self.children.get(cur, []))
        return out

    def is_hub(self, pid: int) -> bool:
        if pid not in self._hubs:
            names = {self.names.get(d, "").lower() for d in self.descendants(pid)} - {""}
            self._hubs[pid] = len(names) >= self.hub_min
        return self._hubs[pid]

    def top(self, pid: int) -> int:
        cur = pid
        for _ in range(64):
            parent = self.ppid_of.get(cur, 0)
            if parent in (0, cur) or parent not in self.ppid_of or parent in SHELL_SESSION_PIDS:
                return cur
            if is_safe_name(self.names.get(parent, "")) or self.is_hub(parent):
                return cur
            cur = parent
        return cur

    def groups(self) -> dict[int, list[int]]:
        groups: dict[int, list[int]] = {}
        for pid in self.names:
            if pid in SHELL_SESSION_PIDS:
                continue
            groups.setdefault(self.top(pid), []).append(pid)
        return groups


def group_processes(entries: list[tuple[int, int, str]], self_pid: int, hub_min: int = 4) -> dict[int, list[int]]:
    """{top pid: member pids}. `self_pid` is accepted for symmetry with the Linux signature."""
    return Tree(entries, hub_min).groups()


def _member_kind(members: list[int], tree: Tree, self_pid: int) -> str:
    if self_pid in members or any(is_self_name(tree.names.get(m, "")) for m in members):
        return "self"
    return "system" if all(is_safe_name(tree.names.get(m, "")) for m in members) else "app"


def is_self_name(name: str) -> bool:
    """True for the manager itself (anything named stillpoint / stillpoint*.exe)."""
    return name.lower().removesuffix(".exe").startswith("stillpoint")


def scan_apps(a: Api | None = None, self_pid: int | None = None) -> list[App]:
    """Group processes into apps and measure each member's working set.

    Processes we cannot open (system, protected, other elevation) are skipped for memory
    but still counted in the tree, so grouping and safety stay correct.
    """
    api = a or globals()["api"]()
    self_pid = os.getpid() if self_pid is None else self_pid
    tree = Tree(api.processes())
    apps: list[App] = []
    for root, members in tree.groups().items():
        procs: list[ProcessInfo] = []
        for pid in members:
            try:
                ws = api.memory_info_pid(pid)
            except OSError:
                continue                          # protected/system process: skip, never fail
            procs.append(ProcessInfo(pid=pid, name=tree.names.get(pid, ""),
                                     working_set=ws["working_set"], private=ws["private"]))
        kind = _member_kind(members, tree, self_pid)
        exe_path = ""
        try:
            exe_path = api.exe_path(root)
        except OSError:
            exe_path = tree.names.get(root, "")
        if kind == "self":
            key, label = "self:stillpoint", "Stillpoint"
        else:
            # A Windows path separator is always present; os.path.isabs would be False off
            # Windows, where this code is also unit-tested.
            full_path = exe_path if (chr(92) in exe_path or "/" in exe_path) else ""
            label = label_for(tree.names.get(root, ""), full_path, api)
            key = f"pid:{root}"
        safe = kind != "app"
        apps.append(App(key=key, label=label, kind=kind, pids=[p.pid for p in procs], procs=procs,
                        root_pid=root, exe=exe_path, applied={"safe": True} if safe else {}))
    apps.sort(key=lambda x: (x.kind == "system", -x.mb))
    return apps


def snapshot(a: Api | None = None) -> Snapshot:
    """One measurement cycle. Never raises on a process that dies mid-scan: skips it."""
    t0 = time.monotonic()
    api = a or globals()["api"]()
    mem = meminfo(api)
    press = pressure_of(mem)
    apps = scan_apps(api)
    fg = foreground_pid(api)
    fg_key = next((x.key for x in apps if fg and (fg in x.pids or x.root_pid == fg)), "")
    return Snapshot(
        t=time.time(), mem=mem,
        mem_psi=PSI(full_avg10=press, some_avg10=press * 0.6, estimated=True),
        io_psi=PSI(), cpu_psi=PSI(), apps=apps,
        scan_ms=(time.monotonic() - t0) * 1000.0,
        foreground_pid=fg, foreground_key=fg_key, commit_ratio=mem.commit_ratio,
    )


# ───────────────────────────── state for the UI ─────────────────────────────

def decorate(apps: list[App], manager) -> None:
    """Merge the manager's current settings into each App.applied so the window can paint
    "braked / protected / paused" without reading the undo stack.

    WHY braked/braking: a brake is undoable, so it is a fact about the undo stack (the
    truth), not about settings (a summary). The one exception is a suspension this session
    did not create (an app relaunched paused): that one is not on the stack and the user
    must still see it, otherwise the row would offer "Pause" for an app already paused.
    """
    for a in apps:
        st = manager.settings.get(a.key, {})
        applied = dict(a.applied)
        applied["brake"] = bool(st.get("brake"))
        applied["protected"] = bool(st.get("protected"))
        applied["braking"] = any(r.kind in ("priority", "throttle") and r.pid in a.pids for r in manager.undo)
        if st.get("paused"):
            applied["frozen"] = not any(r.kind == "suspend" and r.pid in a.pids for r in manager.undo)
        applied["never_kill"] = bool(st.get("never_kill"))
        a.applied = applied


def read_snapshot(a: Api | None = None, manager=None) -> Snapshot:
    """The cycle the window runs: measure, then decorate with the manager's state."""
    s = snapshot(a)
    if manager is not None:
        decorate(s.apps, manager)
    return s
