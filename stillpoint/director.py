"""The director: turns measurements into decisions, and decisions into memory settings.

Rules (all reversible, all limited to the user's own apps):

1. PROTECT the app in front — what you are using leaves last and never goes into swap.
   Released on its own once you have been in another window for ~20 s.
2. BRAKE the heavy app behind — gives memory back to the system and gets its full size
   again the instant it comes to the front.
3. PAUSE (freeze) the app behind that has been idle for a long time — only with consent,
   and it wakes up by itself when it is used again.
4. GIVE EVERYTHING BACK on exit, and when the squeeze ends (with hysteresis, so a short
   spike does not make it flap).

Who is "in front" and who is "behind" comes from the active windows (X11), plus the
protection lists that are never touched (panel, audio and input servers, Stillpoint itself).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .collector import App, Snapshot, read
from .essenciais import is_never_touch, is_signal
from .manager import Manager
from .vigia import Guide

# never enter an automatic rule, not even by accident
NUNCA_MEXER = {
    "xfwm4", "xfdesktop", "xfce4-panel", "xfce4-notifyd", "xfce4-power-manager",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "dbus-daemon",
    "systemd", "systemd-journal", "systemd-logind", "xorg", "xwayland",
    "gnome-keyring-daemon", "polkitd", "upowerd", "mintreport-tray", "nm-applet",
    "blueman-applet", "xfsettingsd", "xfconfd", "wrapper-2.0", "xapp-sn-watcher",
    "xfce4-screensaver", "xiccd", "at-spi", "evolution-alarm-notify",
    "stillpoint",           # never brake itself
}
# the infrastructure, terminal and live-session lists live in `essenciais.py` (shared)


@dataclass
class Regras:
    proteger_foco: bool = True
    frear_atras: bool = True
    pausar_dormente: bool = False          # freezing is more aggressive: only if you turn it on
    desfazer_ao_sair: bool = True
    min_freio_mb: int = 350                # only brakes apps with at least this weight
    min_pausa_s: int = 900                 # only pauses what has been idle for 15 min
    limiar_freio: float = 20.0             # PSI full avg10 from which the brake kicks in
    limiar_soltar: float = 8.0             # below this, with hysteresis, the brake is released
    guidão_mb: int = 1536                  # memory headroom the automation never tries to use
    # The guide is the "emergency ceiling": even under high pressure, the brake is not tightened
    # below it, because squeezing more only pushes the app toward certain death (OOM).


@dataclass
class Decisao:
    when: float
    action: str        # protect | brake | pause | release | undo
    app: str
    motivo: str


@dataclass
class Estado:
    foco_key: str = ""
    foco_desde: float = 0.0
    ultimo_foco: dict[str, float] = field(default_factory=dict)
    freios: dict[str, float] = field(default_factory=dict)   # key → when it went in
    protegido: str = ""
    decisoes: list[Decisao] = field(default_factory=list)
    feitos: list[Decisao] = field(default_factory=list)     # what was actually applied


def _nome(app: App) -> str:
    return "".join(ch for ch in app.label.lower() if ch.isalnum())


def pode_mexer(app: App) -> bool:
    """May the automation touch this app? Infrastructure, terminal, live session: never."""
    low = (app.label + " " + app.key).lower()
    if app.kind != "app" or not app.controllable:
        return False
    return not (is_never_touch(app) or any(n in low for n in NUNCA_MEXER))


class Director:
    """Called once per scan; returns the decisions taken in that cycle."""

    def __init__(self, manager: Manager, rules: Regras | None = None) -> None:
        self.m = manager
        self.r = rules or Regras()
        self.st = Estado()
        self._sem_freio: set[str] = set()   # apps that are already at the safe minimum size
        self.guia = Guide()                 # does the PC stall more or less after braking?

    # ───────────── input ─────────────
    def step(self, snap: Snapshot, janelas: list[dict]) -> list[Decisao]:
        """snap: measurements; janelas: [{pid, titulo, ativa}] from the desktop."""
        try:
            return self._step(snap, janelas)
        except Exception as e:  # noqa: BLE001 - the automation must not die on one bad cycle
            # Nothing here is worth taking the window down for: report and try again next cycle.
            print(f"[stillpoint] automation cycle failed ({type(e).__name__}: {e})", flush=True)
            return []

    def _step(self, snap: Snapshot, janelas: list[dict]) -> list[Decisao]:
        agora = time.time()
        self._ler_foco(snap, janelas, agora)
        self.guia.ciclo(snap, agora)
        novas: list[Decisao] = []
        pressao = snap.mem_psi.full_avg10

        # 1. protect the app in focus
        if self.r.proteger_foco:
            foco = self._app_do_foco(snap)
            if foco is not None and foco.key != self.st.protegido and pode_mexer(foco):
                r = self.m.protect(foco, low_mb=min(max(int(foco.mb * 0.6), 96), 768), swap_mb=32)
                if r.ok:
                    self.st.protegido = foco.key
                    self.st.feitos.append(Decisao(agora, "proteger", foco.label,
                                         "it is in front: it leaves last and is never pushed into swap"))

        # 2. brake the heavy one behind when the system tightens — never below the guide, and never
        #    an app that carries a live session (chat, call, open document)
        if self.r.frear_atras and pressao >= self.r.limiar_freio:
            alvo = self._candidato_freio(snap)
            if alvo is not None and alvo.key not in self.st.freios:
                teto = max(200, int(alvo.mb * 0.65), self.r.guidão_mb)
                if teto < alvo.mb and not self.guia.pausado:
                    r = self.m.brake(alvo, high_mb=teto)
                    if r.ok:
                        self.st.freios[alvo.key] = agora
                        self.st.feitos.append(Decisao(agora, "frear", alvo.label,
                                             f"it weighs {alvo.mb:.0f} MB and is not in use"))
                else:
                    self._sem_freio.add(alvo.key)   # it is already at the safe minimum size

        # 2b. if the pressure becomes extreme, the brake on a live session is released (it does
        #     not insist: squeezing an app the person is using is the shortest path to losing it)
        if pressao >= self.r.limiar_freio * 2:
            for key in list(self.st.freios):
                app = next((a for a in snap.apps if a.key == key), None)
                if app is not None and is_signal(app) and self.m.unbrake(app).ok:
                    self.st.freios.pop(key, None)
                    self._sem_freio.add(key)
                    self.st.feitos.append(Decisao(agora, "soltar", app.label,
                                         "it carries a live session and the pressure went extreme"))

        # 3. release the brake when the squeeze passes, when the app is used again,
        #    or when the brake's safety deadline expires
        expirados = [k for k, t in self.m.brake_until.items() if t <= agora]
        for key in expirados:
            app = next((a for a in snap.apps if a.key == key), None)
            if app is not None and self.m.unbrake(app).ok:
                self.st.freios.pop(key, None)
                self.st.feitos.append(Decisao(agora, "soltar", app.label, "the brake safety timer expired"))
        if pressao <= self.r.limiar_soltar or self.st.foco_key in self.st.freios:
            for key in list(self.st.freios):
                app = next((a for a in snap.apps if a.key == key), None)
                if app is None:
                    self.st.freios.pop(key, None)
                    continue
                if key == self.st.foco_key or pressao <= self.r.limiar_soltar:
                    r = self.m.unbrake(app)
                    if r.ok:
                        self.st.freios.pop(key, None)
                        motivo = "it is in use again" if key == self.st.foco_key else "the squeeze passed"
                        self.st.feitos.append(Decisao(agora, "soltar", app.label, motivo))

        # 4. pause what is sleeping (only if allowed)
        if self.r.pausar_dormente:
            for a in snap.apps:
                if not pode_mexer(a) or a.key == self.st.foco_key or a.frozen or a.mb < 150:
                    continue
                if is_signal(a):
                    continue          # a live session (chat, call, document) is never frozen
                parado = agora - self.st.ultimo_foco.get(a.key, agora)
                if parado >= self.r.min_pausa_s and self._esta_parado(a):
                    r = self.m.pause(a)
                    if r.ok:
                        self.st.feitos.append(Decisao(agora, "pausar", a.label,
                                             f"idle for {parado / 60:.0f} min — it wakes up by itself when used"))

        self.st.decisoes.extend(novas)
        del self.st.decisoes[:-200]
        # 5. is the brake holding? If it stalls more after braking, release it and turn it off for 10 min.
        #    (before the rules above: otherwise a single 3 s pause right on the first cycle —
        #    which is exactly what we want to measure — would release the brake by accident)
        if self.st.freios and self._freio_piorou():
            for key in list(self.st.freios):
                app = next((a for a in snap.apps if a.key == key), None)
                if app is None or self.m.unbrake(app).ok:
                    self.st.freios.pop(key, None)
                    self.st.feitos.append(Decisao(agora, "soltar", app.label if app else key,
                                         "squeezing made the machine stall more: release it and stop"))

        return novas

    def _freio_piorou(self) -> bool:
        """Stalls in 10 min after the brake × before it (at least 3 min of data)."""
        from .vigia import BOOT_MINIMO_S, FREIO_AVISO
        agora = time.time()
        desde = min(self.st.freios.values())
        inicio = self.guia.inicio
        if agora - desde < 180 or desde - inicio < self.guia.BASELINE_MIN:   # decide yet? no
            return False
        # stall rate per 10 min before the brake and after it
        antes = self.guia.travadas(inicio, desde) / max((desde - inicio) / 600, 0.1)
        depois = self.guia.travadas(desde) / max((agora - desde) / 600, 0.1)
        if depois < 2 * max(antes, 1) and depois - antes < FREIO_AVISO:
            return False
        self.guia.pausar()
        return True

    def encerrar(self) -> None:
        """On exit: give the system back the way it was."""
        if self.r.desfazer_ao_sair:
            self.m.undo_last()

    def resumo(self) -> list[Decisao]:
        """Last decisions applied, for the window and the tray to report."""
        return self.st.feitos[-6:][::-1]

    # ───────────── helpers ─────────────
    def _ler_foco(self, snap: Snapshot, janelas: list[dict], agora: float) -> None:
        ativa = next((j for j in janelas if j.get("ativa")), None)
        if not ativa:
            return
        pid = ativa.get("pid") or 0
        app = next((a for a in snap.apps if pid in a.pids), None)
        if app is None:
            # the window pid may be that of a child process; try by the title
            titulo = (ativa.get("titulo") or "").strip().lower()
            if titulo:
                app = next((a for a in snap.apps if a.label.lower() and titulo.startswith(a.label.lower())), None)
        key = app.key if app else ""
        if key != self.st.foco_key:
            if self.st.foco_key:
                self.st.ultimo_foco[self.st.foco_key] = agora
            self.st.foco_key = key
            self.st.foco_desde = agora

    def _app_do_foco(self, snap: Snapshot) -> App | None:
        return next((a for a in snap.apps if a.key == self.st.foco_key), None)

    def _candidato_freio(self, snap: Snapshot) -> App | None:
        cands = [a for a in snap.apps
                 if pode_mexer(a) and a.key != self.st.foco_key and a.mb >= self.r.min_freio_mb
                 and a.key not in self.st.freios and a.key not in self._sem_freio and not a.frozen
                 and not is_signal(a)]     # a live session (chat, call) is never the target
        return max(cands, key=lambda a: a.mb, default=None)

    @staticmethod
    def _esta_parado(app: App) -> bool:
        """Every process asleep with no CPU time in the last moment."""
        for p in app.procs:
            try:
                with open(f"/proc/{p.pid}/stat") as f:
                    estado = f.read().rsplit(")", 1)[-1].split()[0]
            except OSError:
                continue
            if estado not in ("S", "T", "t"):
                return False
        return True


# ───────────── windows (X11) ─────────────
def janelas_ativas() -> list[dict]:
    """Read the desktop windows (X11). Returns [] without a graphical server."""
    try:
        import gi
        gi.require_version("Gdk", "3.0")
        gi.require_version("Wnck", "3.0")
        from gi.repository import Gdk, Wnck
    except (ImportError, ValueError):
        return []
    try:
        screen = Wnck.Screen.get_default()
        if screen is None:
            return []
        screen.force_update()
        ativa = screen.get_active_window()
        saida = []
        for w in screen.get_windows():
            pid = w.get_pid()
            saida.append({"pid": pid, "titulo": w.get_name() or "", "ativa": w == ativa})
        return saida
    except Exception:
        return []


# ───────────── state sentence ─────────────
def frase(s: Snapshot, foco: str | None) -> str:
    p = max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6)
    io = s.io_psi.full_avg10
    if p >= 35:
        return "The system is stalling for lack of memory."
    if p >= 12:
        return "Memory is getting tight."
    if io >= 15:
        return "The disk is slowing everything down."
    if foco:
        return f"{foco} is protected."
    return "Nothing is squeezing the memory."


def decisoes_recentes(d: Director) -> list[tuple[str, str]]:
    """(sentence, kind) of what the director did recently, for the window."""
    nomes = {"proteger": "protected", "frear": "braked", "soltar": "released", "pausar": "paused"}
    return [(f"{nomes.get(x.action, x.action)}: {x.app}", x.action) for x in d.resumo()]
