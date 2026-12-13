"""Safety rules: essentials are never squeezed, the guide limits the brake, the guide stops it.

Run with: python3 tests/test_essentials.py   (Linux, no root, no display: uses a fake manager).
"""
from __future__ import annotations

import os
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stillpoint import essenciais as ess                        # noqa: E402
from stillpoint.director import Director, Regras, pode_mexer   # noqa: E402
from stillpoint.vigia import BOOT_MINIMO_S, Guide              # noqa: E402


class FakeApp:
    def __init__(self, label, comm="", cmd="", kind="app", cgroups=("/cg",), mb=900.0, shells=()):
        self.key = "app:" + label.lower().replace(" ", "-")
        self.label, self.comm, self.cmd, self.kind, self.cgroups = label, comm, cmd, kind, list(cgroups)
        self.pss_kb = int(mb * 1024)
        self.applied = {"low": 0, "high": 2 ** 63 - 1, "frozen": False}
        self.procs = [types.SimpleNamespace(pid=1, name=comm, pss_kb=self.pss_kb,
                                            oom_score_adj=0, shell=s) for s in shells]

    @property
    def mb(self):
        return self.pss_kb / 1024

    @property
    def frozen(self):
        return False

    @property
    def controllable(self):
        return bool(self.cgroups)


class FakeManager:
    def __init__(self):
        self.calls = []
        self.brake_until = {}

    def _ok(self):
        return types.SimpleNamespace(ok=True, message="ok")

    def protect(self, a, **kw):
        self.calls.append(("protect", a.label))
        return self._ok()

    def brake(self, a, high_mb=None):
        self.calls.append(("brake", a.label, high_mb))
        return self._ok()

    def unbrake(self, a):
        self.calls.append(("unbrake", a.label))
        return self._ok()

    def pause(self, a):
        self.calls.append(("pause", a.label))
        return self._ok()


class FakeSnap:
    def __init__(self, apps, pressure=0.0):
        self.apps = apps
        self.mem_psi = types.SimpleNamespace(full_avg10=pressure, full_total_us=0)
        self.io_psi = types.SimpleNamespace(full_avg10=0.0, full_total_us=0)


def _ore(other):
    return types.SimpleNamespace(travadas=other)


def test_infrastructure_is_essential():
    for comm in ("pipewire", "xfce4-panel", "panel-1-whisker", "ibus-daemon", "systemd", "dbus-daemon"):
        assert ess.is_never_touch(FakeApp(comm, comm=comm)), comm
    assert pode_mexer(FakeApp("pipewire", comm="pipewire")) is False


def test_terminals_and_shells_are_essential():
    assert ess.is_never_touch(FakeApp("bash", comm="bash"))
    assert ess.is_shell(FakeApp("bash", comm="bash"))
    # a script running in the terminal is not an essential app
    assert ess.is_shell(FakeApp("grep", comm="grep", cmd="grep -r foo")) is False
    # a graphical app opened from the terminal is still an app
    assert ess.is_shell(FakeApp("code", comm="code")) is False


def test_live_sessions_are_signal_apps():
    assert ess.is_signal(FakeApp("DeepAI Code", comm="deepai-code"))
    assert ess.is_signal(FakeApp("Some name", comm="zoom"))
    # infrastructure is not a "live session" just because it is running
    assert ess.is_signal(FakeApp("pipewire", comm="pipewire")) is False


def test_director_never_brakes_essentials_or_sessions():
    m = FakeManager()
    d = Director(m, Regras())
    apps = [FakeApp("Pipewire", comm="pipewire"),
            FakeApp("DeepAI Code", comm="deepai-code"),
            FakeApp("Just a game", comm="jogo", mb=2000)]
    d.step(FakeSnap(apps, pressure=30.0), [])
    nomes = [c[1] for c in m.calls if c[0] == "brake"]
    assert "Pipewire" not in nomes
    assert "DeepAI Code" not in nomes        # a live session is never braked by the automation
    assert "Just a game" in nomes                 # the ordinary heavy one still is


def test_guide_never_squeezes_below_minimum_size():
    m = FakeManager()
    d = Director(m, Regras())
    apps = [FakeApp("Small", comm="small", mb=1400)]     # already below the guide (1536 MB)
    d.step(FakeSnap(apps, pressure=40.0), [])
    assert not [c for c in m.calls if c[0] == "brake"], "does not squeeze below the guide"


def test_guide_stops_the_brake_when_it_makes_things_worse():
    m = FakeManager()
    d = Director(m, Regras())
    apps = [FakeApp("Heavy", comm="heavy", mb=3000)]
    d.step(FakeSnap(apps, pressure=40.0), [])
    assert [c for c in m.calls if c[0] == "brake"]
    # baseline: 4 calm min (2 cycles); after the brake: 3 cycles of 2 stalls
    agora = time.time()
    d.guia.hist = [(agora - 400, _ore(0)), (agora - 300, _ore(0)),   # before: 5 min without stalls
                   (agora - 225, _ore(2)), (agora - 180, _ore(2)),  # after: 6 stalls
                   (agora - 140, _ore(2)), (agora - 100, _ore(2)),
                   (agora - 60, _ore(2)), (agora - 20, _ore(2))]
    d.st.freios = {"app:heavy": agora - 240}              # braked 4 min ago
    assert d._freio_piorou() is True
    assert d.guia.pausado is True
    # and with the guide paused, the brake does not come back
    m.calls.clear()
    d.step(FakeSnap(apps, pressure=40.0), [])
    assert not [c for c in m.calls if c[0] == "brake"]


def test_guide_needs_baseline_before_judging():
    m = FakeManager()
    d = Director(m, Regras())
    apps = [FakeApp("Heavy", comm="heavy", mb=3000)]
    d.step(FakeSnap(apps, pressure=40.0), [])
    agora = time.time()
    d.guia.hist = [(agora - 30, _ore(0)), (agora - 10, _ore(5))]     # braked 10 s ago
    d.st.freios = {"app:heavy": agora - 10}
    assert agora - (agora - 10) < 180
    assert d._freio_piorou() is False, "less than 3 min after the brake decides nothing"
    assert BOOT_MINIMO_S >= 120


def test_stall_counter_reads_kernel_totals():
    g = Guide()
    snap1 = types.SimpleNamespace(mem_psi=types.SimpleNamespace(full_total_us=10e6),
                                  io_psi=types.SimpleNamespace(full_total_us=5e6))
    snap2 = types.SimpleNamespace(mem_psi=types.SimpleNamespace(full_total_us=13.5e6),   # +3.5 s
                                  io_psi=types.SimpleNamespace(full_total_us=12e6))
    g.ciclo(snap1, 1000.0)
    c = g.ciclo(snap2, 1003.0)
    assert c.travadas >= 3 and c.lag_dispo == 1


def test_real_collector_exposes_the_totals_the_guide_uses():
    """The bug this test exists for: the guide read `full_total_us`, the collector never
    parsed it, and the automatic crashed on its first cycle instead of measuring."""
    if not os.path.exists("/proc/pressure/memory"):          # Linux only
        return
    from stillpoint.collector import parse_psi
    p = parse_psi("/proc/pressure/memory")
    assert getattr(p, "full_total_us", None) is not None, "PSI has no full_total_us"
    assert p.full_total_us > 0, "the kernel's accumulated stall time was not read"
    # and what the guide does with it must not raise on that same real reading
    g = Guide()
    snap = types.SimpleNamespace(mem_psi=p, io_psi=parse_psi("/proc/pressure/io"))
    g.ciclo(snap, 1000.0)
    g.ciclo(snap, 1003.0)


def test_a_broken_cycle_is_reported_not_hidden():
    """A timer that raises is dropped by GTK and the window freezes on old numbers."""
    from stillpoint.director import Guide as G2, Regras, Director
    import inspect
    src = inspect.getsource(Director.step)
    assert "except Exception" in src, "one failed automation cycle must not stop the automation"
    ui = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "stillpoint", "ui.py")
    body = open(ui, encoding="utf-8").read()
    assert "def _refresh(self)" in body and "measuring cycle failed" in body, \
        "the measuring cycle must be guarded and say when it fails"
    assert isinstance(G2().BASELINE_MIN, (int, float)) and isinstance(Regras(), Regras)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_")):
        try:
            fn()
            print(f"ok    {name}")
        except AssertionError as e:
            failures += 1
            print(f"FAILED {name}: {e}")
    print("failures: %d" % failures if failures else "all good")
    sys.exit(1 if failures else 0)
