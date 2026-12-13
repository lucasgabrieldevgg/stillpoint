"""Collects real system data: memory, pressure (PSI), the user's apps and cgroups.

Reads only /proc and /sys/fs/cgroup. Groups the user's processes into "apps" the way that
matters to the person: by the application (.desktop) and/or by the cgroup scope that
systemd controls (that is what makes it possible to divide memory for real).
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

USER = os.getuid()
HOME = os.path.expanduser("~")
USER_SERVICE = f"/user.slice/user-{USER}.slice/user@{USER}.service"   # cgroup v2 path (without /sys/fs/cgroup)
def _self_pid() -> int:
    return os.getpid()


SELF_PID = _self_pid()
UNLIMITED = 1 << 62

# Session infrastructure: shown as "system", never paused.
INFRA = (
    "dsh-", "flatpak-session-helper", "xdg-desktop-portal", "xdg-document-portal",
    "xdg-permission-store", "pipewire", "wireplumber", "at-spi", "dbus", "gvfs",
    "evolution-", "gnome-keyring", "pulseaudio", "filter-chain", "dconf", "gcr-",
    "ssh-agent", "xfce4-notifyd", "xfce4-power-manager", "xfsettingsd", "xfconfd",
    "xfce4-session", "xfwm4", "xfce4-panel", "xembedsniproxy", "xss-lock", "gpg-agent",
    "bluetooth", "xfce4-clipman", "nm-applet", "xfce4-screenshooter", "applet",
    "t3-resource-mon", "systemd", "resolve1", "xdg-", "xfdesktop", "mintreport",
    "blueman-", "wrapper-2.0", "panel", "evolution-", "emote",
)
# Process names that must never be frozen (that would be "poking" the system).
PROTECTED_EXES = {
    "xfdesktop", "light-locker", "xfce4-screensaver", "xss-lock", "python3", "python3.12",
    "sh", "bash", "dash", "xdg-desktop-portal-gtk", "xfce4-clipman", "nm-applet",
}
NEVER_FREEZE_PROCS = {
    "systemd", "dbus-daemon", "Xorg", "Xwayland", "xfwm4", "xfce4-panel", "xfce4-session",
    "xfsettingsd", "xfconfd", "xembedsniproxy", "pipewire", "wireplumber", "gnome-keyring",
    "xfce4-notifyd", "xfce4-power-manager", "dconf-service", "at-spi-bus-launcher",
    # shells and language hosts are not "apps" for grouping (they use the package rule)
    "bash", "sh", "dash", "zsh", "fish", "python3", "python3.12", "node", "socat", "envycontrol",
    "desktop-file-validate", "gdbus", "gio", "gvfsd", "ssh-agent", "gpg-agent",
}


def read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def write(path: str, value: str) -> tuple[bool, str]:
    # cgroup v2 requires a single write, with no extra line break
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC)
        try:
            os.write(fd, value.encode())
        finally:
            os.close(fd)
        return True, ""
    except OSError as e:
        return False, str(e)


def int_file(path: str, default: int) -> int:
    try:
        return int(read(path).strip())
    except ValueError:
        return default


# ───────────────────────────── PSI / memory ─────────────────────────────

@dataclass
class PSI:
    some_avg10: float = 0.0
    some_avg60: float = 0.0
    full_avg10: float = 0.0
    full_avg60: float = 0.0
    # accumulated stall time since boot, in microseconds: the difference between two
    # readings is the real time the system spent stalled (used by the self-correction guide)
    some_total_us: float = 0.0
    full_total_us: float = 0.0


def parse_psi(path: str) -> PSI:
    p = PSI()
    for line in read(path).splitlines():
        parts = line.split()
        if not parts:
            continue
        vals = {}
        for kv in parts[1:]:
            if "=" in kv:
                k, v = kv.split("=", 1)
                try:
                    vals[k] = float(v)
                except ValueError:
                    pass
        if parts[0] == "some":
            p.some_avg10 = vals.get("avg10", 0.0)
            p.some_avg60 = vals.get("avg60", 0.0)
            p.some_total_us = vals.get("total", 0.0)
        elif parts[0] == "full":
            p.full_avg10 = vals.get("avg10", 0.0)
            p.full_avg60 = vals.get("avg60", 0.0)
            p.full_total_us = vals.get("total", 0.0)
    return p


@dataclass
class MemInfo:
    total_kb: int = 0
    available_kb: int = 0
    free_kb: int = 0
    swap_total_kb: int = 0
    swap_free_kb: int = 0
    zram_used_kb: int = 0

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


def meminfo() -> MemInfo:
    m = MemInfo()
    for line in read("/proc/meminfo").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        k, v = parts[0].rstrip(":"), int(parts[1])
        if k == "MemTotal":
            m.total_kb = v
        elif k == "MemAvailable":
            m.available_kb = v
        elif k == "MemFree":
            m.free_kb = v
        elif k == "SwapTotal":
            m.swap_total_kb = v
        elif k == "SwapFree":
            m.swap_free_kb = v
    for line in read("/proc/swaps").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 5 and "zram" in parts[0]:
            m.zram_used_kb += int(parts[3])
    return m


# ───────────────────────────── processos / apps ─────────────────────────────

_DESKTOP_NAMES: dict[str, str] = {}
# ambiguous binaries: several apps use the same path (e.g. /opt/<folder before bin>/…)
GENERIC_CHANNEL_PROC = {"bash", "sh", "dash", "sandbox", "electron", "chrome-sandbox", "zygote",
                        "zygote64", "node", "python3", "python"}
AMBIGUOUS_DIRS = {"bin", "lib", "libexec", "lib64", "python3", "python3.12", "x86_64-linux-gnu", "node"}


def desktop_apps() -> dict[str, str]:
    """basename(executable) → readable .desktop name (to show the name the person knows)."""
    if _DESKTOP_NAMES:
        return _DESKTOP_NAMES
    dirs = [f"{HOME}/.local/share/applications", "/usr/share/applications",
            "/var/lib/flatpak/exports/share/applications", f"{HOME}/.local/share/flatpak/exports/share/applications"]
    xdg = os.environ.get("XDG_DATA_DIRS", "")
    dirs += [os.path.join(d, "applications") for d in xdg.split(":") if d]
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".desktop"):
                continue
            txt = read(os.path.join(d, n))
            if not txt or "NoDisplay=true" in txt:
                continue
            name = exec_line = ""
            for line in txt.splitlines():
                if line.startswith("Name=") and not name:
                    name = line[5:].strip()
                elif line.startswith("Exec=") and not exec_line:
                    exec_line = line[5:].strip()
            if not name or not exec_line:
                continue
            exe = exec_line.split()[0].strip('"').strip("'")
            base = os.path.basename(exe)
            _DESKTOP_NAMES.setdefault(base, name)
    return _DESKTOP_NAMES


def _desktop_name(dbase: str) -> str:
    """Readable name of a .desktop; uses the XDG_DESKTOP_FILE file itself when it exists."""
    cands = [dbase]
    env = os.environ.get("STILLPOINT_DESKTOP_DIR")  # used only in the tests
    dirs = [f"{HOME}/.local/share/applications", "/usr/share/applications"]
    xdg = os.environ.get("XDG_DATA_DIRS", "")
    dirs += [os.path.join(d, "applications") for d in xdg.split(":") if d]
    if env:
        dirs.insert(0, env)
    for d in dirs:
        if not d:
            continue
        txt = read(os.path.join(d, cands[0] + ".desktop"))
        nome = next((l[5:].strip() for l in txt.splitlines() if l.startswith("Name=")), "")
        if nome:
            return nome
    if dbase in desktop_apps():
        return desktop_apps()[dbase]
    return ""


def _climb_to_app(exe: str) -> str:
    """/opt/App/bin/app → App ; /usr/share/App/app.py → App."""
    for marker in ("/share/", "/opt/", "/Flatpak/"):
        if marker in exe:
            rest = exe.split(marker, 1)[1].split("/")
            # valid package = folder before a bin/: /opt/App/bin/app → App
            if len(rest) > 2 and rest[0] not in AMBIGUOUS_DIRS and rest[1] in ("bin", "lib", "libexec"):
                return rest[0]
            if len(rest) > 1 and rest[0] not in AMBIGUOUS_DIRS:
                return rest[0]
            if len(rest) > 1 and rest[0] not in AMBIGUOUS_DIRS and rest[1].startswith("app"):
                return rest[0]
    return ""


@dataclass
class ProcessInfo:
    pid: int
    name: str
    pss_kb: int
    oom_score_adj: int
    shell: str = ""      # terminal this process was opened in (bash, tmux…), if any


@dataclass
class App:
    key: str
    label: str
    kind: str = "app"            # app | terminal | infra | self
    cgroups: list[str] = field(default_factory=list)  # escopos systemd (controle real)
    pids: list[int] = field(default_factory=list)
    procs: list[ProcessInfo] = field(default_factory=list)
    pss_kb: int = 0
    applied: dict = field(default_factory=dict)

    @property
    def comm(self) -> str:
        """Name of the main process (for the essentials lists)."""
        return self.procs[0].name if self.procs else ""

    @property
    def cmd(self) -> str:
        return read(f"/proc/{self.pids[0]}/cmdline").replace("\0", " ") if self.pids else ""

    @property
    def controllable(self) -> bool:
        return bool(self.cgroups)

    @property
    def mb(self) -> float:
        return self.pss_kb / 1024.0

    @property
    def frozen(self) -> bool:
        if not self.cgroups:
            return False
        return all(read(c + "/cgroup.freeze").strip() == "1" for c in self.cgroups)

    @property
    def memory_low(self) -> int:
        return sum(int_file(c + "/memory.low", 0) for c in self.cgroups)

    @property
    def memory_high(self) -> int:
        vals = [int_file(c + "/memory.high", UNLIMITED) for c in self.cgroups]
        return min(vals) if vals else UNLIMITED

    @property
    def swap_high(self) -> int:
        vals = [int_file(c + "/memory.swap.high", UNLIMITED) for c in self.cgroups]
        return min(vals) if vals else UNLIMITED

    @property
    def swap_max(self) -> int:
        vals = [int_file(c + "/memory.swap.max", UNLIMITED) for c in self.cgroups]
        return min(vals) if vals else UNLIMITED

    @property
    def pressure(self) -> float:
        if not self.cgroups:
            return 0.0
        return max(parse_psi(c + "/memory.pressure").some_avg60 for c in self.cgroups)


class ProcCache:
    """PSS via smaps_rollup is expensive (ms per process): it is recomputed at most every N s;
    between reads it scales the RSS from /proc/<pid>/status."""

    def __init__(self, ttl: float = 6.0) -> None:
        self.ttl = ttl
        self.data: dict[int, tuple[float, int, int]] = {}  # pid → (t0, pss_kb, rss_kb)

    def pss(self, pid: int) -> int | None:
        now = time.monotonic()
        old = self.data.get(pid)
        rss = _vm_rss(pid)
        if old and now - old[0] < self.ttl and rss > 0:
            ratio = min(1.5, rss / old[2]) if old[2] else 1.0
            return int(old[1] * ratio)
        pss = None
        for line in read(f"/proc/{pid}/smaps_rollup").splitlines():
            if line.startswith("Pss:"):
                pss = int(line.split()[1])
                break
        if pss is None:
            return None
        self.data[pid] = (now, pss, rss or pss)
        return pss


def _vm_rss(pid: int) -> int:
    for line in read(f"/proc/{pid}/status").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


def _proc_stat_fields(pid: int) -> list[str]:
    txt = read(f"/proc/{pid}/stat")
    if not txt:
        return []
    return txt.rsplit(")", 1)[-1].split()


def _uid(pid: int) -> int:
    for line in read(f"/proc/{pid}/status").splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            return int(parts[1]) if len(parts) > 1 else -1
    return -1


def _cgroup_of(pid: int) -> str:
    for line in read(f"/proc/{pid}/cgroup").splitlines():
        if line.startswith("0::"):
            return line[3:].strip()
    return ""


def _desktop_for_binary(exe: str) -> str:
    """Finds the .desktop whose Exec is this binary (or the .desktop with the same name)."""
    if not exe:
        return ""
    base = os.path.basename(exe)
    import shlex
    cands = []
    for d, exe_line, name in _desktop_index():
        try:
            parts = shlex.split(exe_line)
        except ValueError:
            parts = exe_line.split()
        for part in parts[:2]:
            if os.path.basename(part) == base:
                cands.append(os.path.join(d, name))
                break
    return cands[0] if cands else ""


_DESK_INDEX: list[tuple[str, str, str]] | None = None


def _desktop_index() -> list[tuple[str, str, str]]:
    """(dir, Exec text, file name) of every visible .desktop."""
    global _DESK_INDEX
    if _DESK_INDEX is not None:
        return _DESK_INDEX
    idx = []
    dirs = [f"{HOME}/.local/share/applications", "/usr/share/applications", "/var/lib/flatpak/exports/share/applications"]
    for d in dirs:
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for name in entries:
            if not name.endswith(".desktop"):
                continue
            try:
                with open(os.path.join(d, name), "r", encoding="utf-8", errors="replace") as f:
                    txt = f.read().split("\n\n")[0]
            except OSError:
                continue
            exec_line = next((l[5:].strip() for l in txt.splitlines() if l.startswith("Exec=")), "")
            idx.append((d, exec_line, name))
    _DESK_INDEX = idx
    return idx


def _desktop_of(pid: int) -> str:
    env = read(f"/proc/{pid}/environ")
    for item in env.split("\0") if env else ():
        if item.startswith("XDG_DESKTOP_FILE="):
            return item.split("=", 1)[1]
    return ""


def _exec_of(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def _resolve_app(pid: int) -> tuple[str, str, str]:
    """walks up the tree to the first ancestor that belongs to an installed package
    or comes from a .desktop; returns (key, label, reason)."""
    names = desktop_apps()
    seen = 0
    cur = pid
    while cur > 1 and seen < 12:
        seen += 1
        d = _desktop_of(cur)
        if d:
            base = os.path.basename(d).removesuffix(".desktop")
            return "app:" + base, names.get(os.path.basename(_exec_of(cur)), "") or _pretty(base), "desktop"
        exe = _exec_of(cur)
        pkg = _climb_to_app(exe)
        # packages too generic identify nothing
        if pkg and pkg not in AMBIGUOUS_DIRS and pkg not in ("ollama",):
            return "pkg:" + pkg, names.get(os.path.basename(exe), "") or pkg, "pkg"
        ppid = 1
        for line in read(f"/proc/{cur}/status").splitlines():
            if line.startswith("PPid:"):
                ppid = int(line.split()[1])
                break
        if ppid == cur or ppid == 1:
            break
        cur = ppid
    return "", "", ""


_TERMINAIS = {
    "xfce4-terminal", "gnome-terminal", "gnome-terminal-", "konsole", "alacritty", "kitty",
    "foot", "wezterm", "tilix", "xterm", "lxterminal", "terminator", "urxvt", "rxvt",
    "st", "ptyxis", "kgx", "guake", "yakuake", "code", "code-oss", "tmux: server",
    "tmux", "screen", "sshd", "systemd", "init", "systemd --user", "cond", "bash", "zsh",
}


def _terminal_de(pid: int) -> str:
    """Walks up the process tree and returns the terminal this process is in ('' if none).
    It costs a few reads per process and helps never touch what is inside a terminal."""
    atual, passos = pid, 0
    while atual > 1 and passos < 12:
        try:
            campos = read(f"/proc/{atual}/stat").rsplit(")", 1)[-1].split()
            nome = read(f"/proc/{atual}/comm").strip()
        except OSError:
            return ""
        if nome in _TERMINAIS:
            return nome
        # terminal session: the sid points to the emulator; the graphical session points to systemd/init
        if passos and campos[3] == str(atual):
            return nome if nome in _TERMINAIS else ""
        try:
            atual = int(campos[1])
        except (IndexError, ValueError):
            return ""
        passos += 1
    return ""


def _comm(pid: int) -> str:
    return read(f"/proc/{pid}/comm").strip()


def _is_infra(name: str, exe: str) -> bool:
    low = (name + " " + exe).lower()
    return any(pat.strip("-") in low for pat in INFRA if pat)


_ACTIVE_KINDS_PRIORITY = {"app": 0, "sistema": 1, "terminal": 2, "infra": 3, "self": 4}




PREFIX_ORDER = {"app": 0, "pkg": 1, "exe": 2}


def _canon(key: str) -> str:
    """Key without the prefix: 'app:org.deepai.code' and 'pkg:deepai-code' become 'deepaicode'."""
    base = key.split(":", 1)[1].replace(".desktop", "")
    if base.endswith(".scope") or base.endswith(".service"):
        base = base.rsplit("-", 1)[0] if base.endswith(".scope") else base.rsplit(".", 1)[0]
    if base.startswith("app-"):
        base = base[4:]
    # 'org.deepai.code' and 'deepai-code' are the same app: drop the "org." and the suffix
    for pref in ("org.", "com.", "io.", "dev.", "net."):
        if base.startswith(pref):
            base = base[len(pref):]
    # "deepai.code" is the same app as "DeepAI Code" → becomes "deepaicode"; "gio.open" stays "gioopen"
    if base.count(".") == 1:
        base = "".join(base.split("."))
    # "DeepAI Code" e "deepai-code" -> "deepaicode"; "python3.14" e "python3.12" -> "python3"
    canon = "".join(ch for ch in base.lower() if ch.isalnum())
    if canon.startswith("python3"):
        return "python3"
    return canon


def scan_apps(cache: ProcCache | None = None) -> list[App]:
    try:
        return _scan_apps(cache or ProcCache())
    except (FileNotFoundError, ProcessLookupError):
        # processes dying during the scan: try once more, without cache
        return _scan_apps(ProcCache(ttl=0.5))


def _scan_apps(cache: ProcCache) -> list[App]:
    names = desktop_apps()
    groups: dict[str, App] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        pid = int(d)
        if pid == _self_pid() or _uid(pid) != USER:
            continue
        fields = _proc_stat_fields(pid)
        if not fields:
            continue
        if not _comm(pid):   # some processes hide the name (kernel threads, ptrace)
            continue
        state = fields[0]
        if state in ("Z", "X"):  # zumbi
            continue
        comm = _comm(pid)
        exe = _exec_of(pid)
        pss = cache.pss(pid)
        if pss is None:
            pss = _vm_rss(pid)
        cg = _cgroup_of(pid)
        cgroup_ctl = None
        if cg.startswith(USER_SERVICE + "/"):
            rel = cg[len(USER_SERVICE) + 1:]
            leaf = rel.rsplit("/", 1)[-1]
            if (leaf.startswith(("app-", "stillpoint-"))
                    or (rel.startswith("session.slice/") and leaf.endswith(".service"))) \
                    and not _is_infra(leaf, exe):
                cgroup_ctl = cg
        desktop = _desktop_of(pid)
        pkg = _climb_to_app(exe)
        # app from /opt/<App>/… with a .desktop whose Exec points to the same binary
        if not desktop and pkg:
            desktop = _desktop_for_binary(exe)
        # readable identity: .desktop > package > executable name
        if desktop:
            dbase = os.path.basename(desktop).removesuffix(".desktop")
            key = "app:" + dbase
            label = _desktop_name(dbase) or names.get(os.path.basename(exe), "") or _pretty(dbase)
        elif pkg:
            # DeepAI Code (no space) ≠ DeepAI Code (with space) as identity = "pkg:" only for genesys
            # separate: normalizes case/spaces to match the apps
            key = "pkg:" + "".join(ch for ch in pkg.lower() if ch.isalnum())
            label = names.get(os.path.basename(exe), "") or pkg
        else:
            key = "exe:" + os.path.basename(exe or comm).lower()
            label = names.get(os.path.basename(exe or comm), "") or (os.path.basename(exe) or comm)
        exe_base = os.path.basename(exe)
        if not cgroup_ctl or not desktop:
            rk, rl, _ = _resolve_app(pid)
            if rk:
                key, label = rk, rl
        if comm.startswith("stillpoint") or (exe_base.startswith("python3") and "stillpoint" in read(f"/proc/{pid}/cmdline").replace("\0", " ")):
            key, label = "self:stillpoint", "Stillpoint"
        kind = "app"
        if key.startswith("self:"):
            kind = "self"
        elif _is_infra(comm, exe) or exe_base in PROTECTED_EXES or _is_infra(exe_base, exe):
            kind = "infra"
        elif comm in ("bash", "zsh", "sh", "fish", "python3", "python3.12", "node", "ollama") or "terminal" in exe.lower() \
                or "tilix" in exe.lower() or "konsole" in exe.lower() or "kitty" in exe.lower():
            if key.startswith("exe:") and comm in ("python3", "python3.12", "node", "ollama"):
                kind = "terminal" if comm in ("python3", "python3.12") else "app"
            else:
                kind = "terminal"
        if key.startswith("exe:"):
            # executable with no known package and no scope of its own: shown, but not controlled
            kind = "sistema"
        elif cgroup_ctl and not _is_infra(comm, exe) and exe_base not in PROTECTED_EXES and kind == "app":
            kind = "app"
        a = groups.get(key)
        if a is None:
            a = App(key=key, label=label, kind=kind)
            groups[key] = a
        if _ACTIVE_KINDS_PRIORITY[kind] < _ACTIVE_KINDS_PRIORITY[a.kind]:
            a.kind = kind
        a.pids.append(pid)
        a.pss_kb += pss
        a.procs.append(ProcessInfo(pid=pid, name=comm, pss_kb=pss,
                                   oom_score_adj=int_file(f"/proc/{pid}/oom_score_adj", 0),
                                   shell=_terminal_de(pid)))
        if cgroup_ctl and cgroup_ctl not in a.cgroups:
            a.cgroups.append(cgroup_ctl)
    # ASSOC: "trigger" processes (e.g. wrappers of an app's binary) join the app whose
    # cgroup scope is the same — otherwise they would show up as separate apps
    by_cg: dict[str, App] = {}
    for a in groups.values():
        for cg in a.cgroups:
            by_cg.setdefault(cg, a)
    for a in list(groups.values()):
        for proc in list(a.procs):
            cg = _cgroup_of(proc.pid)
            owner = by_cg.get(cg)
            # only associate if the process is a "channel" one (generic name), not a copy of the app
            canal = proc.name in GENERIC_CHANNEL_PROC
            if owner is not None and owner is not a and canal:
                owner.pids.append(proc.pid); owner.procs.append(proc); owner.pss_kb += proc.pss_kb
                a.pids.remove(proc.pid); a.procs.remove(proc); a.pss_kb -= proc.pss_kb
    # merges identities that are the same app (e.g. "app:org.deepai.code" and "pkg:deepai-code")
    alias: dict[str, App] = {}
    for k, a in groups.items():
        canon = _canon(k)
        if canon not in alias:
            alias[canon] = a
        else:
            dono = alias[canon]
            dono.pids += a.pids; dono.procs += a.procs; dono.pss_kb += a.pss_kb
            dono.cgroups = list(dict.fromkeys(dono.cgroups + a.cgroups))
            if dono.key.startswith("pkg:") and a.key.startswith("app:"):
                dono.key, dono.label = a.key, a.label
            if a.cgroups:
                dono.cgroups = list(dict.fromkeys(dono.cgroups + a.cgroups))
    groups = {}
    for k, a in alias.items():
        groups[a.key] = a
    # drops the empty ones and re-evaluates control now that the scopes are together
    groups = {k: v for k, v in groups.items() if v.pids}
    # applies the current cgroup state (to show brake/protection already active)
    for a in groups.values():
        a.applied = {
            "low": a.memory_low, "high": a.memory_high, "swap": a.swap_high,
            "swapmax": a.swap_max, "frozen": a.frozen, "pressure": a.pressure,
        }
        a.procs.sort(key=lambda p: -p.pss_kb)
    def ordem(a: App):
        pref = a.key.split(":", 1)[0]
        return (not a.controllable, PREFIX_ORDER.get(pref, 3), -a.pss_kb)

    return sorted(groups.values(), key=ordem)


def _pretty(slug: str) -> str:
    s = slug.replace("-", " ").replace("_", " ").strip()
    if "." in s:  # com.example.App
        s = s.rsplit(".", 1)[-1]
    return s[:1].upper() + s[1:] if s else slug


# ───────────────────────────── snapshot ─────────────────────────────

LEVEL_FILES = ("memory.low", "memory.high", "memory.swap.high", "memory.swap.max")


def save_levels(apps: list[App], path: str) -> int:
    """Saves the memory setting of each app (only those with a scope of their own).
    TSV format: key, scope, file, value — readable by hand, easy to audit."""
    import time
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Stillpoint: memory settings saved at {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        for a in apps:
            for cg in a.cgroups:
                for nome in LEVEL_FILES:
                    val = read(f"/sys/fs/cgroup{cg}/{nome}").strip()
                    if val:
                        f.write(f"{a.key}\t{cg}\t{nome}\t{val}\n")
                        n += 1
    return n


def load_levels(path: str) -> list[tuple[str, str, str, str]]:
    linhas = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                partes = line.rstrip("\n").split("\t")
                if len(partes) == 4:
                    linhas.append(tuple(partes))  # type: ignore[arg-type]
    except FileNotFoundError:
        pass
    return linhas


@dataclass
class Snapshot:
    t: float
    mem: MemInfo
    mem_psi: PSI
    io_psi: PSI
    cpu_psi: PSI
    apps: list[App]
    swappiness: int
    page_cluster: int
    scan_ms: float = 0.0


def snapshot(cache: ProcCache | None = None) -> Snapshot:
    t0 = time.monotonic()
    apps = scan_apps(cache)
    return Snapshot(
        t=time.time(),
        mem=meminfo(),
        mem_psi=parse_psi("/proc/pressure/memory"),
        io_psi=parse_psi("/proc/pressure/io"),
        cpu_psi=parse_psi("/proc/pressure/cpu"),
        apps=apps,
        swappiness=int_file("/proc/sys/vm/swappiness", 0),
        page_cluster=int_file("/proc/sys/vm/page-cluster", 3),
        scan_ms=(time.monotonic() - t0) * 1000,
    )
