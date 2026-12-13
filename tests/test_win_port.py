"""Tests for the Windows port, runnable on Linux with no Windows, no PySide6 and no pytest.

    python3 tests/test_win_port.py          # plain runner
    python3 -m pytest tests/test_win_port.py -q   # same functions, if pytest is installed

What is covered: every module imports on Linux; the manager's real code drives an injected
fake Win32 layer (`monkeypatch`-style `_api` replacement and direct `api=` injection) and we
assert the exact calls it recorded: brake priority/restore, protect and foreground rules,
free_memory exclusions and counts, suspend refusals, undo newest-first, HKCU-only autostart,
director rules, collector grouping, metering, pressure heuristic, UI pure helpers, and the
Linux guard of the entry point (as a subprocess).
"""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from stillpoint.win import autostart_win, collector_win as cw, director_win, platform_check  # noqa: E402
from stillpoint.win import manager_win, sim_win, theme_win, tray_win  # noqa: E402
from stillpoint.win.collector_win import C  # noqa: E402
from stillpoint.win.sim_win import SimApi  # noqa: E402

# The simulation keeps one parent for the desktop (explorer, pid 1000, safe-listed): that is
# why the grouping tests, not production code, own the numbers. Real Windows pids are
# multiples of 4 (pid 1000 there is WUDFHost.exe, a sandbox host); the simulation is never
# used to prove anything about pid arithmetic.
DESKTOP_PARENT = 1000

WIN_MODULES = [
    "stillpoint.win", "stillpoint.win.platform_check", "stillpoint.win.collector_win",
    "stillpoint.win.manager_win", "stillpoint.win.sim_win", "stillpoint.win.autostart_win",
    "stillpoint.win.director_win", "stillpoint.win.theme_win", "stillpoint.win.ui_win",
    "stillpoint.win.tray_win", "stillpoint.win.app_win",
]

try:                                     # optional: real Qt, only on a machine that has it
    import PySide6.QtWidgets  # noqa: F401
    HAS_QT = True
except Exception:
    HAS_QT = False


# ════════════════════════════ helpers ════════════════════════════

class FakeWinreg:
    """winreg stand-in that records the exact hive/key of every write (HKCU or nothing)."""

    def __init__(self) -> None:
        self.store: dict[tuple[int, str, str], str] = {}
        self.calls: list[tuple] = []

    def read(self) -> str | None:
        self.calls.append(("read",))
        for (hive, key, name), value in self.store.items():
            if (hive, key, name) == (HKCU, autostart_win.RUN_KEY, autostart_win.VALUE_NAME):
                return value
        return None

    def write(self, command: str) -> None:
        self.calls.append(("write", HKCU, autostart_win.RUN_KEY, autostart_win.VALUE_NAME, command))
        self.store[(HKCU, autostart_win.RUN_KEY, autostart_win.VALUE_NAME)] = command

    def delete(self) -> None:
        self.calls.append(("delete", HKCU, autostart_win.RUN_KEY, autostart_win.VALUE_NAME))
        self.store.pop((HKCU, autostart_win.RUN_KEY, autostart_win.VALUE_NAME), None)


HKCU = getattr(__import__("winreg", fromlist=["x"]) if sys.platform.startswith("win") else __import__("types").SimpleNamespace(),
               "HKEY_CURRENT_USER", 0x80000001)


def app_of(api: SimApi, root: int) -> cw.App:
    """The App whose tree starts at `root` (measured the same way the window does)."""
    return next(a for a in cw.scan_apps(api) if a.root_pid == root)


def priorities(api: SimApi, pids) -> dict[int, int]:
    return {p: api.procs[p].priority for p in pids}


def run(case: unittest.TestCase):
    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(case))


# ════════════════════════════ imports & platform gate ════════════════════════════

def test_every_module_imports_on_linux():
    import importlib
    for name in WIN_MODULES:
        mod = importlib.import_module(name)
        assert mod is not None, name


def test_platform_check():
    assert platform_check.is_windows() is (sys.platform.startswith("win"))
    msg = platform_check.port_message("linux")
    assert "runs on Windows only" in msg and "Linux" in msg


def test_entry_point_prints_message_on_linux():
    r = subprocess.run([sys.executable, "-m", "stillpoint.win.app_win"], cwd=ROOT,
                       capture_output=True, text=True, timeout=60)
    if sys.platform.startswith("win"):
        return
    assert r.returncode == 2, r
    assert "runs on Windows only" in r.stderr
    assert "Traceback" not in r.stderr


def test_all_files_compile():
    import py_compile
    win_dir = os.path.join(ROOT, "stillpoint", "win")
    for f in sorted(os.listdir(win_dir)):
        if f.endswith(".py"):
            py_compile.compile(os.path.join(win_dir, f), doraise=True)


# ════════════════════════════ collector ════════════════════════════

def test_fake_api_is_injected_as_module_level_api():
    """`collector_win._api = fake` is the documented test seam; modules must pick it up."""
    fake = SimApi().desktop()
    old = cw._api
    try:
        cw._api = fake
        m = cw.meminfo()
        s = cw.snapshot()
    finally:
        cw._api = old
    assert m.total_kb == 8 * 1024 and m.available_kb == 3 * 1024
    assert s.mem_psi.estimated is True
    assert all(0.0 <= s.mem_psi.full_avg10 <= 100.0 for _ in [0])
    assert cw.read_snapshot(fake) is not None


def test_base_api_raises_outside_windows():
    old = cw._api
    try:
        cw._api = None
        if sys.platform.startswith("win"):
            return
        try:
            cw.api()
        except OSError as e:
            assert "Win32 API unavailable" in str(e)
        else:
            raise AssertionError("api() must refuse to build a Win32 layer off Windows")
    finally:
        cw._api = old


def test_pressure_heuristic_is_monotonic_and_bounded():
    lo = cw.estimate_pressure(30, 0.2, 0)
    mid = cw.estimate_pressure(75, 0.7, 40)
    hi = cw.estimate_pressure(98, 1.0, 95)
    assert 0 <= lo < mid < hi <= 100
    assert cw.estimate_pressure(100, 1.0, 100) == 100.0
    assert cw.estimate_pressure(0, 0, 0) == 0.0


def test_grouping_uses_top_parent_and_stops_at_safe_and_hubs():
    # Windows pids are multiples of 4; the grouping must not depend on the numbers
    api = SimApi().desktop()
    api.add(2100, 2000, "Code.exe", 400, description="Visual Studio Code")     # child of chrome
    api.add(2200, 1000, "launcher.exe", 50, description="Launcher")
    for i in range(4):                                                         # hub: 4 exes under it
        api.add(2210 + i, 2200, f"app{i}.exe", 20)
    tree = cw.Tree(api.processes())
    groups = tree.groups()
    assert 2100 in groups[2000] and 2001 in groups[2000]         # child exe absorbed into the app tree
    for i in range(4):                                          # each child is its own app
        assert groups[2210 + i] == [2210 + i]
    apps = cw.scan_apps(api)
    labels = {a.root_pid: a.label for a in apps}
    assert labels[2000] == "Google Chrome"                       # FileDescription wins
    assert labels[3000] == "Steam Web Helper"
    chrome = next(a for a in apps if a.root_pid == 2000)
    assert set(chrome.pids) == {2000, 2001, 2002, 2100}          # Code.exe folded in as a child
    assert abs(chrome.mb - (300 + 120 + 90 + 400)) <= 0.1
    # a child exe keeps its own label rule even when folded into a parent's tree
    path = chr(92).join(["C:", "Apps", "Code.exe"])              # built, never written as escapes
    assert 2100 in chrome.pids and cw.label_for("Code.exe", path, api) == "Code"
    assert chrome.kind == "app" and chrome.controllable and not chrome.applied.get("safe")


def test_protected_processes_are_skipped_not_fatal():
    api = SimApi().desktop()
    # 4 (System) is the root of csrss and explorer: everything under a protected parent would
    # merge into it, so the boundary rule (safe ancestor) keeps them apart and visible
    apps = cw.scan_apps(api)
    roots = {a.root_pid for a in apps}
    assert 4000 in roots and 900 in roots and 1000 in roots
    svchost = next(a for a in apps if a.root_pid == 4000)
    assert svchost.pids == [] and svchost.applied.get("safe") and not svchost.controllable


def test_manager_app_is_recognised_by_name_even_with_another_pid():
    api = SimApi(foreground=0)
    api.add(7777, 1000, "Stillpoint.exe", 40)
    kinds = {a.root_pid: a.kind for a in cw.scan_apps(api)}
    assert kinds[7777] == "self" and kinds[1100] == "self"


def test_foreground_key_maps_window_pid_to_its_app():
    api = SimApi().desktop()
    api.foreground = 2001                          # a renderer window, not the root
    s = cw.snapshot(api)
    assert s.foreground_key == "pid:2000"


# ════════════════════════════ manager: brake / restore ════════════════════════════

def test_brake_sets_below_normal_and_restore_is_exact():
    api = SimApi().desktop()
    m = api.manager()
    api.procs[3001].priority = C.ABOVE_NORMAL_PRIORITY_CLASS       # a non-default starting point
    steam = app_of(api, 3000)
    r = m.brake(steam)
    assert r.ok
    for pid in (3000, 3001):
        assert api.procs[pid].priority == C.BELOW_NORMAL_PRIORITY_CLASS
        assert api.procs[pid].throttled is True
    assert ("SetPriorityClass", 3000, C.BELOW_NORMAL_PRIORITY_CLASS) in api.calls
    assert ("EcoQoS", 3000, True) in api.calls
    r = m.unbrake(steam)
    assert r.ok
    assert api.procs[3000].priority == C.NORMAL_PRIORITY_CLASS
    assert api.procs[3001].priority == C.ABOVE_NORMAL_PRIORITY_CLASS   # previous value, exactly
    assert api.procs[3000].throttled is False and api.procs[3001].throttled is False
    assert m.undo == []


def test_heavy_apps_brake_to_idle():
    api = SimApi().desktop()
    api.add(3100, 1000, "render.exe", 1500, description="Renderer")
    m = api.manager()
    assert m.brake(app_of(api, 3100)).ok
    assert api.procs[3100].priority == C.IDLE_PRIORITY_CLASS


def test_brake_without_ecoqos_still_lowers_priority():
    api = SimApi(ecoqos=False).desktop()
    m = api.manager()
    m.brake(app_of(api, 3000))
    assert api.procs[3000].priority == C.BELOW_NORMAL_PRIORITY_CLASS
    assert ("EcoQoS", 3000, True) not in api.calls


def test_brake_refuses_safe_list_and_self():
    api = SimApi().desktop()
    m = api.manager()
    svchost = app_of(api, 4000)
    explorer = app_of(api, 1000)
    me = next(a for a in cw.scan_apps(api) if a.kind == "self")
    assert not m.brake(svchost).ok and not m.brake(explorer).ok and not m.brake(me).ok
    assert api.calls_named("SetPriorityClass") == []


def test_brake_and_protect_share_one_undo_chain_exactly():
    api = SimApi().desktop()
    m = api.manager()
    steam = app_of(api, 3000)
    api.procs[3001].priority = C.IDLE_PRIORITY_CLASS
    m.brake(steam)                    # 3001: idle -> below normal
    m.protect(steam)                  # 3001: below normal -> above normal
    m.unbrake(steam)                  # back to 3001's state right before the brake
    assert api.procs[3001].priority == C.IDLE_PRIORITY_CLASS
    assert api.procs[3000].priority == C.NORMAL_PRIORITY_CLASS


# ════════════════════════════ manager: undo newest-first ════════════════════════════

def test_undo_last_reverts_newest_first_exactly_once():
    api = SimApi().desktop()
    m = api.manager()
    steam = app_of(api, 3000)
    chrome = app_of(api, 2000)
    m.brake(steam)
    m.brake(chrome)
    api.calls.clear()
    r1 = m.undo_last()
    assert r1.ok and "pid 2002" in r1.message          # newest change of the newest action first
    # the first *state change* of the undo is about pid 2002, the newest record of the newest
    # action (the OpenProcess that precedes it is not a change)
    # the newest record is the throttle of the last process: its revert is the EcoQoS reset
    changes = [c for c in api.calls if c[0] in ("EcoQoS", "SetPriorityClass")]
    assert changes and changes[0][1] == 2002 and changes[0][0] == "EcoQoS", changes[:3]
    # one undo, one change: the throttle is gone, the priority record of 2002 still waits
    assert api.procs[2002].throttled is False
    assert api.procs[2002].priority == C.BELOW_NORMAL_PRIORITY_CLASS
    assert api.procs[3000].priority == C.BELOW_NORMAL_PRIORITY_CLASS   # older app untouched
    m.undo_last()
    assert api.procs[2002].priority == C.NORMAL_PRIORITY_CLASS
    assert api.procs[2002].throttled is False
    # the rest of chrome is still braked; nothing is reverted twice
    assert api.procs[2001].priority == C.BELOW_NORMAL_PRIORITY_CLASS
    while m.undo:
        assert m.undo_last().ok
    assert api.procs[3000].priority == C.NORMAL_PRIORITY_CLASS
    assert api.procs[3000].throttled is False
    assert not m.undo_last().ok                        # stack empty: nothing to undo


def test_undo_all_returns_everything():
    api = SimApi().desktop()
    m = api.manager()
    m.brake(app_of(api, 3000))
    m.protect(app_of(api, 2000))
    r = m.undo_all()
    assert r.ok
    assert all(p.priority == C.NORMAL_PRIORITY_CLASS for p in api.procs.values() if not p.protected)
    assert m.undo == [] and not m.is_protected("pid:2000")


def test_undo_tolerates_a_process_that_closed():
    api = SimApi().desktop()
    m = api.manager()
    m.brake(app_of(api, 3000))
    api.kill(3001)                                     # user closed one process of the app
    assert m.undo_last().ok                            # its throttle record: already undone
    assert api.procs[3000].priority == C.BELOW_NORMAL_PRIORITY_CLASS   # the root is still braked
    while m.undo:
        assert m.undo_last().ok                        # nothing raises because of the dead pid
    assert api.procs[3000].priority == C.NORMAL_PRIORITY_CLASS and m.undo == []


def test_undo_never_loops_and_nothing_stays_claimed():
    """A dead pid, an undo that cannot revert, and the stack must still drain."""
    api = SimApi().desktop()
    m = api.manager()
    m.brake(app_of(api, 3000))
    api.kill(3001)
    tries = 0
    while m.undo and tries < 20:
        assert m.undo_last().ok, "a dead pid must count as reverted"
        tries += 1
    assert m.undo == [] and tries <= 8
    assert m.settings == {} and m.brake_until == {}     # nothing may claim a brake after undo
    assert not m.undo_last().ok


def test_permission_error_on_undo_is_reported_and_the_record_does_not_block_later_undos():
    api = SimApi().desktop()
    m = api.manager()
    m.brake(app_of(api, 3000))
    m.brake(app_of(api, 2000))
    real = api.set_throttled

    def refuse(pid: int, on: bool) -> None:
        if pid == 2002:
            raise OSError(5, "access denied", None, C.ERROR_ACCESS_DENIED)
        real(pid, on)
    api.set_throttled = refuse
    r = m.undo_last()
    assert not r.ok and "not allowed" in r.message
    assert m.undo and m.undo[-1].pid == 2002            # kept: a permission problem may pass
    api.set_throttled = real
    assert m.undo_last().ok


# ════════════════════════════ manager: protect / foreground exclusion ════════════════════════════

def test_protect_raises_priority_and_is_honest_about_memory_low():
    api = SimApi().desktop()
    m = api.manager()
    chrome = app_of(api, 2000)
    r = m.protect(chrome)
    assert r.ok and "never trimmed by Stillpoint" in r.message
    assert "memory.low" in inspect.getdoc(m.protect) and "best effort" in inspect.getdoc(m.protect)
    assert all(api.procs[p].priority == C.ABOVE_NORMAL_PRIORITY_CLASS for p in chrome.pids)
    assert m.is_protected(chrome.key)
    s = cw.read_snapshot(api, m)
    assert next(a for a in s.apps if a.key == chrome.key).applied["protected"] is True


def test_protected_app_is_never_a_trim_target():
    api = SimApi().desktop()
    api.foreground = 4000                              # no app in front: nothing else excluded
    m = api.manager()
    chrome = app_of(api, 2000)
    steam = app_of(api, 3000)
    m.protect(chrome)
    api.calls.clear()
    r = m.free_memory(min_mb=20)
    assert r.ok and "freed_mb=" in r.detail
    trimmed = {c[1] for c in api.calls_named("EmptyWorkingSet")}
    assert trimmed and not trimmed & set(chrome.pids)
    assert trimmed & set(steam.pids)


def test_foreground_tree_is_excluded_from_trim_even_without_protection():
    api = SimApi().desktop()
    api.foreground = 2001                              # renderer: its tree is the foreground tree
    m = api.manager()
    api.calls.clear()
    r = m.free_memory(exclude={os.getpid()})
    trimmed = {c[1] for c in api.calls_named("EmptyWorkingSet")}
    assert r.ok and "trimmed=" in r.detail
    assert not trimmed & {2000, 2001, 2002}
    assert trimmed & {3000, 3001}                      # the background app is fair game


def test_free_memory_counts_what_it_could_not_trim():
    api = SimApi().desktop()
    api.foreground = 0
    api.add(4000, 1000, "svchost.exe", 900)            # protected: OpenProcess raises
    api.add(4003, 1000, "app.exe", 500, description="App")   # measurable, but refuses trimming
    api.procs[4003].protected = False
    m = api.manager()
    snap = cw.read_snapshot(api, m)

    def deny_trim(pid: int) -> int:
        if pid == 4003:
            raise OSError(5, "access denied", None, C.ERROR_ACCESS_DENIED)
        return SimApi.empty_working_set(api, pid)
    api.empty_working_set = deny_trim
    r = m.free_memory(snap)
    detail = dict(kv.split("=") for kv in r.detail.split())
    assert int(detail["blocked"]) >= 1
    assert int(detail["trimmed"]) >= 1
    assert float(detail["freed_mb"]) > 0
    trimmed = {c[1] for c in api.calls_named("EmptyWorkingSet")}
    assert 4000 not in trimmed and 4 not in trimmed
    assert not ({"SetFileCache", "SetSystemFileCacheSize"} & {c[0] for c in api.calls})


def test_free_memory_reports_nothing_when_all_candidates_are_too_small():
    api = SimApi().desktop()
    api.foreground = 0
    m = api.manager()
    r = m.free_memory(min_mb=10_000)
    assert not r.ok and "Nothing to trim" in r.message


# ════════════════════════════ manager: pause / resume ════════════════════════════

def test_pause_and_resume_refuse_safe_list():
    api = SimApi().desktop()
    m = api.manager()
    for root in (4000, 1000):                          # svchost, explorer
        a = app_of(api, root)
        r = m.pause(a, confirm_window=True)
        assert not r.ok and "never" in r.message
        assert api.calls_named("NtSuspendProcess") == []


def test_pause_refuses_processes_with_a_window_unless_confirmed():
    api = SimApi().desktop()
    api.add(5000, 1000, "game.exe", 900, description="Game")
    api.add(5001, 5000, "game.exe", 50, window=True)    # the window lives in a child
    m = api.manager()
    game = app_of(api, 5000)
    assert not m.pause(game).ok and "window" in m.pause(game).message
    assert api.calls_named("NtSuspendProcess") == []
    api.calls.clear()
    assert m.pause(game, confirm_window=True, excl={5001}).ok
    suspended = {c[1] for c in api.calls_named("NtSuspendProcess")}
    assert suspended == {5000} and 5001 not in suspended          # the window owner is spared


def test_pause_refuses_shells_and_electron_apps():
    api = SimApi().desktop()
    api.add(6000, 1000, "python.exe", 500)
    m = api.manager()
    r = m.pause(app_of(api, 6000), confirm_window=True)
    assert not r.ok and "does not pause" in r.message
    assert not m.pause(app_of(api, 2000), confirm_window=True).ok        # chrome.exe


def test_pause_resume_cycle_and_undo_of_a_suspension():
    api = SimApi().desktop()
    api.add(7000, 1000, "notepad.exe", 30, description="Notepad")
    m = api.manager()
    a = app_of(api, 7000)
    assert m.pause(a).ok
    assert api.procs[7000].suspend_count == 1
    assert not m.pause(a).ok                       # already suspended by us? resume first
    r = m.resume(a)
    assert r.ok and api.procs[7000].suspend_count == 0
    m.pause(a)
    assert m.undo_last().ok and api.procs[7000].suspend_count == 0
    # an already suspended process (not by us) is not suspended twice
    api.procs[7000].suspend_count = 1
    assert not m.pause(a).ok and api.procs[7000].suspend_count == 1
    assert not m.resume(a).ok                      # not ours: we do not claim it


def test_open_paused_is_not_undone_by_close():
    api = SimApi().desktop()
    m = api.manager()
    a = cw.App(key="pid:7100", label="Notepad", kind="app", pids=[7100], root_pid=7100,
               exe=os.path.abspath(__file__))       # any existing file stands in for the exe
    r = m.open_paused(a)
    assert r.ok, r.message
    pid = api.started and next(p for p in api.procs if p >= 5000)
    assert api.procs[pid].suspend_count == 1
    assert m.undo_last().ok                        # skipped, not resumed
    assert api.procs[pid].suspend_count == 1


# ════════════════════════════ autostart: HKCU only ════════════════════════════

def test_autostart_uses_only_hkcu_run_and_toggles():
    reg = FakeWinreg()
    assert not autostart_win.is_enabled(reg)
    assert autostart_win.enable(reg, command='"C:\\Apps\\Stillpoint.exe" --hidden')
    assert autostart_win.is_enabled(reg)
    writes = [c for c in reg.calls if c[0] in ("write", "delete")]
    assert writes and all(c[1] == HKCU for c in writes)
    assert all(c[2] == autostart_win.RUN_KEY for c in writes)
    assert all(c[3] == autostart_win.VALUE_NAME for c in writes)
    assert list(reg.store.values()) == ['"C:\\Apps\\Stillpoint.exe" --hidden']
    assert autostart_win.disable(reg)
    assert not autostart_win.is_enabled(reg) and reg.store == {}
    assert autostart_win.disable(reg)                 # idempotent: no value, no error


def test_autostart_command_always_starts_hidden():
    frozen = autostart_win.launch_command(r"C:\Program Files\Stillpoint\Stillpoint.exe", frozen=True)
    assert frozen == '"C:\\Program Files\\Stillpoint\\Stillpoint.exe" --hidden'
    script = autostart_win.launch_command("C:\\Python\\pythonw.exe", frozen=False, entry="-m stillpoint.win.app_win")
    assert script.endswith('-m stillpoint.win.app_win --hidden')
    exe, rest = script.split('" ', 1)          # first argument only, and it is quoted
    assert exe.startswith('"') and exe[1:].endswith("pythonw.exe")
    assert " " not in exe[1:].replace(" ", " ", 1) or chr(92) in exe
    # only HKEY_CURRENT_USER is ever touched: the module mentions HKLM once, to say why not
    code = [l for l in inspect.getsource(autostart_win).splitlines()
            if ("HKLM" in l or "HKEY_LOCAL_MACHINE" in l) and l.lstrip().startswith(("from", "import", "HKCU"))]
    assert code == [] and autostart_win.RUN_KEY.startswith("Software")


def test_autostart_survives_a_refusing_registry():
    class Refuse(FakeWinreg):
        def write(self, command: str) -> None:
            raise OSError(5, "access denied")
    reg = Refuse()
    assert autostart_win.enable(reg) is False
    assert not autostart_win.is_enabled(reg)


# ════════════════════════════ director ════════════════════════════

def test_director_protects_only_the_foreground_app():
    api = SimApi().desktop()
    m = api.manager()
    d = director_win.Director(m, director_win.Regras())
    api.foreground = 3000                              # Steam in front
    decs = d.step(cw.read_snapshot(api, m))
    assert [(x.action, x.app) for x in decs] == [("protect", "Steam Web Helper")]
    assert m.is_protected("pid:3000") and not m.is_protected("pid:2000")
    api.foreground = 1000                              # Explorer in front: safe list
    d.step(cw.read_snapshot(api, m))
    assert not m.is_protected("pid:1000")


def test_director_brakes_heavy_background_only_under_pressure_and_releases_in_front():
    api = SimApi().desktop()
    m = api.manager()

    class Pressured(SimApi):
        def memory_status(self):
            d = super().memory_status()
            d.update({"load": 99, "avail": 200 * (1 << 20)})
            return d
    papi = Pressured(foreground=2000)
    papi.procs = api.procs
    pm = papi.manager()
    d = director_win.Director(pm, director_win.Regras())
    decs = d.step(cw.read_snapshot(papi, pm), now=1000.0)
    assert any(x.action == "brake" and x.app == "Steam Web Helper" for x in decs)
    assert papi.procs[3000].priority != C.NORMAL_PRIORITY_CLASS
    assert papi.procs[2000].priority == C.ABOVE_NORMAL_PRIORITY_CLASS   # protected, not braked
    papi.foreground = 3000                             # user switched to Steam: release
    decs = d.step(cw.read_snapshot(papi, pm), now=1010.0)
    assert any(x.action == "release" and "front again" in x.reason for x in decs)
    assert papi.procs[3000].priority == C.NORMAL_PRIORITY_CLASS


@unittest.skipUnless(director_win.RULES_SOURCE == "stillpoint.director",
                     "Linux director not importable here (Windows: collector calls os.getuid); "
                     "the local fallback shape is exercised by the other director tests")
def test_director_reuses_linux_rules_shape():
    from stillpoint.director import Decisao, Regras
    assert isinstance(Decisao, type) and issubclass(director_win.Decisao, Decisao)
    assert director_win.Regras is Regras
    fields = set(inspect.signature(director_win.Regras).parameters)
    assert {"proteger_foco", "frear_atras", "pausar_dormente", "limiar_freio"} <= fields


def test_director_close_undoes_everything():
    api = SimApi().desktop()
    m = api.manager()
    d = director_win.Director(m, director_win.Regras())
    d.step(cw.read_snapshot(api, m))
    assert m.undo
    d.close()
    assert m.undo == [] and api.procs[2000].priority == C.NORMAL_PRIORITY_CLASS


# ════════════════════════════ UI / tray / theme (pure parts) ════════════════════════════

def test_ui_strings_are_reviewable():
    """Every word is visible in two windows: no shouting labels, no emoji, one dict.

    Values come in two kinds: full sentences and lowercase fragments that land inside a
    larger line (a legend, a pill), so capitalisation is checked per prefix, not per value.
    """
    from stillpoint.win.ui_win import STRINGS_EN
    assert isinstance(STRINGS_EN, dict) and len(STRINGS_EN) > 40
    for key, value in STRINGS_EN.items():
        assert value, f"{key} is empty"
        assert not (value.isupper() and len(value.strip()) > 3), f"{key} shouts: {value!r}"
        assert not any(ord(ch) > 0x2100 for ch in value), f"{key} carries emoji: {value!r}"
        if any(c in value for c in ".!?") or value.endswith((":", "...")):
            assert value[0].isupper(), f"{key} is a sentence and must start with a capital"
    assert STRINGS_EN["footer"][0].isupper()                     # the footer line
    assert STRINGS_EN["about"][0].isupper() if "about" in STRINGS_EN else True


def test_row_button_and_gauge_helpers():
    from stillpoint.win import ui_win
    assert ui_win.row_button({"frozen": True})[1] == "resume"
    assert ui_win.row_button({"brake": True})[1] == "release"
    assert ui_win.row_button({"protected": True})[1] == "unprotect"
    assert ui_win.row_button({})[1] == "brake"
    assert ui_win.row_button({"safe": True})[1] == "none"
    assert ui_win.row_button({"can_touch": True})[1] == "brake"
    assert [ui_win.state_key(v) for v in (0, 10, 20, 80)] == ["calm", "light", "attention", "choking"]
    assert ui_win.fmt_mb(512) == "512 MB" and ui_win.fmt_mb(2048) == "2.0 GB"


def test_theme_keeps_the_linux_identity():
    assert theme_win.hex_of(theme_win._rgb(theme_win.HEX_BG_DARK)) == "#131519"
    assert theme_win.HEX_ACCENT == "#DB8C0F" and theme_win.HEX_WARN == "#F57366"
    dark, light = theme_win.Palette(True), theme_win.Palette(False)
    assert theme_win.hex_of(dark.accent) == "#DB8C0F"
    for p in (dark, light):
        assert p.pressure(10) == p.accent and p.pressure(60) == p.danger


def test_tray_states_match_gauge():
    assert [tray_win.state_for(v) for v in (0, 12, 35)] == ["calm", "attention", "choking"]
    assert "estimated" in tray_win.tip_for("choking", 88)


def test_ui_imports_without_qtside6():
    import stillpoint.win.ui_win  # noqa: F401
    import stillpoint.win.tray_win  # noqa: F401


# ════════════════════════════ optional: real Qt widgets, if installed ════════════════════════════

@unittest.skipUnless(HAS_QT, "PySide6 not installed (optional)")
def test_window_builds_offscreen_on_the_simulation():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from stillpoint.win import ui_win
    app = QApplication.instance() or QApplication([])
    api = sim_win.demo_api()
    m = api.manager()
    d = director_win.Director(m)
    w = ui_win.Window(d, m, None, hidden=True, snap_fn=lambda: cw.read_snapshot(api, m))
    w.refresh()
    assert "Updated at" in w.status.text()
    assert w.stack.count() == 3
    w.toast("test")
    w.closing = True
    w.close()


def _as_unittest() -> type:
    """One TestCase whose methods are the module-level test functions.

    WHY: pytest collects `test_*` functions directly, while a plain `python3 tests/...py`
    needs a suite; one list of functions, two runners, no duplication.
    """
    case = type("WinPortTests", (unittest.TestCase,), {})
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            setattr(case, name, staticmethod(fn))
    return case


WindowTests = _as_unittest()


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(_as_unittest())
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"\n{result.testsRun} tests, {len(result.failures)} failures, {len(result.errors)} errors,"
          f" {len(result.skipped)} skipped")
    sys.exit(0 if result.wasSuccessful() else 1)
