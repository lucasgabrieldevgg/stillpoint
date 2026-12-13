# Stillpoint on Windows

Stillpoint watches how close a machine is to choking and takes small, reversible steps to let
it breathe. The Linux app applies real memory pressure controls from the kernel's cgroup v2
(`memory.low`, `memory.high`, PSI). Windows offers nothing equivalent, so this port does the
honest version: it measures what Windows exposes, and it acts on CPU scheduling, priority,
the working set and (optionally) suspension. Everything it does can be undone from the same
running instance.

The port lives in `stillpoint/win/` and speaks English. It does not touch the Linux modules.

## What really works

| Feature | Mechanism | Notes |
| --- | --- | --- |
| Memory used / available | `GlobalMemoryStatusEx` | exact, no privileges |
| Commit charge | `GetPerformanceInfo` | shows whether Windows is over-committing |
| App list and grouping | `CreateToolhelp32Snapshot` + `Process32First/Next` | children grouped under the top-most parent of the same session, so browser and Electron tabs read as one app |
| App labels | `version.dll` FileDescription | falls back to the exe name |
| Per-app memory | `K32GetProcessMemoryInfo` | working set and private bytes; processes that refuse to open are listed with zero and marked not controllable |
| Brake | priority BELOW_NORMAL (IDLE above 1.2 GB) + EcoQoS | slows a heavy background app without closing anything |
| Release | exact previous priority class per process | restored from the value read before the change |
| Protect | priority ABOVE_NORMAL + never a trim target | see the limits below |
| Free memory | `EmptyWorkingSet` | background apps only, biggest first, bounded per click |
| Pause | `ntdll.NtSuspendProcess` / `NtResumeProcess` | off by default, refuses shells, language hosts, Electron apps and anything with a window |
| Undo | a stack of records, newest first, exactly once | closing the app returns everything |

## What does not work, or only partly

- **No `memory.low`.** Protect raises priority, keeps the app out of `free_memory` and keeps it
  out of EcoQoS. It reserves no memory: Windows may still trim or page it. The message the app
  shows says "best effort" for this reason.
- **No PSI.** Windows has no pressure stall information. The gauge reads an *estimate* from RAM
  load, commit ratio and swap use (`collector_win.estimate_pressure`), labelled as estimated
  everywhere it appears. It moves with the same things PSI moves with; it is not a measurement.
- **No `memory.high`.** Braking slows CPU use; it does not cap memory. A leaking app keeps
  leaking.
- **`EmptyWorkingSet` is best effort.** It asks Windows to page out an app's working set. The
  freed pages may come back on the next use, and Stillpoint cannot verify the trim helped.
  `SetSystemFileCacheSize` is deliberately not used: it is global and needs admin rights.
- **EcoQoS needs Windows 10 1607+** and can be overridden by policy or by the power plan. When
  it is unavailable, braking still lowers priority.
- **`NtSuspendProcess` is undocumented.** It is stable in practice but not a contract. Stillpoint
  refuses to suspend anything that has a visible window, any shell or interpreter, and any
  Electron/Chromium app (Chrome, Edge, Teams, Slack, Discord...), because suspending those
  hangs windows or breaks IPC.
- **FileDescription is taken from the first language translation** the version resource lists.
  Localised installs may show a translated name.
- **Suspend baselines are approximate.** Before suspending, Stillpoint reads the thread suspend
  count so that one resume undoes exactly one pause. Threads created later inherit the count.
- **Single instance** uses a named mutex. A second launch asks the running window to show
  itself; it cannot pass its command line to the existing instance.

## Running it

```bat
python -m stillpoint.win.app_win            :: normal start (window + tray)
python -m stillpoint.win.app_win --hidden   :: start in the tray, no window (used at login)
python -m stillpoint.win.app_win --demo     :: simulated desktop, no Win32 calls beyond measurement
python -m stillpoint.win.app_win --dry-run  :: real measurements, simulated actions
python -m stillpoint.win.app_win --diagnose :: print what the machine supports, then exit
```

On Linux those commands print that this port runs on Windows and exit with code 2.

Requirements: Python 3.10+ and `pip install --user PySide6`. Inter is fetched at first start
into `%LOCALAPPDATA%\Stillpoint\fonts`; until then the UI uses Segoe UI. No font is bundled.

## Open at login

"Open at login" writes one value under
`HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`, named `Stillpoint`, holding the
executable path plus `--hidden`. It never touches `HKEY_LOCAL_MACHINE`, the Startup folder or
the Task Scheduler, and it needs no administrator rights. Turning it off deletes only that
value.

## Building a single executable

```bat
pip install --user pyinstaller PySide6
pyinstaller --noconsole --onefile --name Stillpoint stillpoint/win/app_win.py
```

The result is `dist\Stillpoint.exe`. `--noconsole` matters: without it a console window opens and
closing it kills the tray icon. When frozen, the login entry stores the exe path instead of the
module invocation, which the app detects automatically.

## Tests

```
python tests\test_win_port.py        :: plain runner, no pytest needed
python -m pytest tests\test_win_port.py -q
```

The suite runs on any OS. It replaces the Win32 layer with `stillpoint/win/sim_win.py` (a
deterministic simulated desktop that refuses protected processes the way Windows does) and
asserts the exact calls the manager made: priority classes before and after, EcoQoS flags,
trims, suspensions and undo order. Tests that need PySide6 skip themselves when it is absent.

## What still needs a real Windows machine

None of the following has been executed against a real Windows kernel. The code is written to
fail soft (skip, never crash) in each case, but only a Windows machine can confirm behaviour.

1. Every ctypes signature in `Api._declare`: structures, 64-bit handle types, `ctypes.WinDLL`
   lookups for `kernel32`, `psapi`, `version`, `user32`, `ntdll`, `advapi32`.
2. `SetProcessInformation` / `PROC_POWER_THROTTLING_EXECUTION_SPEED` accepted on Win10 1607+
   and on Win11, and inherited by child processes.
3. `GetPriorityClass` / `SetPriorityClass` round-trip on a real app with several processes,
   including one started at ABOVE_NORMAL or HIGH by its own launcher.
4. `K32GetProcessMemoryInfo` with `PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ` on
   elevated, protected and UWP processes.
5. Grouping through `ApplicationFrameHost`, `RuntimeBroker` and Windows Terminal job objects,
   where children are re-parented.
6. `NtSuspendProcess` / `NtResumeProcess` on a real app, plus the thread suspend-count baseline
   from `Thread32First`.
7. `EmptyWorkingSet` on background apps: how much is really released and how fast it comes back.
8. `EnumWindows` ownership for UWP apps (the window belongs to `ApplicationFrameHost`).
9. HKCU Run entry visible in Task Manager > Startup after a reboot.
10. The system tray icon and DPI scaling on 125%/150% displays.
11. The PyInstaller build above, including the tray icon and the single-instance mutex in a
    frozen executable.

Report anything that misbehaves; each item above maps to a small, isolated function.
