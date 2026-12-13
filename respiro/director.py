"""O condutor: transforma medidas em decisões, e decisões em ajustes de memória.

Regras (todas desfazíveis, todas só em apps do próprio usuário):

1. PROTEGER o app em foco — o que você está usando sai por último e não vai para o swap.
   Solta sozinho quando você troca de janela por mais de ~20 s.
2. FREAR o app pesado que está atrás — devolve memória ao sistema e o retoca ao voltar
   para a frente (o freio sai no mesmo instante em que o app ganha foco).
3. PAUSAR (congelar) o app atrás que está parado há muito tempo — só com permissão e com
   despertar automático quando ele for usado de novo.
4. DESFAZER TUDO ao sair, e também quando o apertão acaba (com histerese, para não ficar
   ligando e desligando em picos curtos).

A decisão de quem é "foco" e quem é "atrás" vem das janelas ativas (X11) e das regras de
proteção que nunca são tocadas (painel, mensageiro do sistema, o próprio Respiro).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .collector import App, Snapshot, read
from .manager import Manager

# nunca entram em regra automática, nem por acidente
NUNCA_MEXER = {
    "xfwm4", "xfdesktop", "xfce4-panel", "xfce4-notifyd", "xfce4-power-manager",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "dbus-daemon",
    "systemd", "systemd-journal", "systemd-logind", "xorg", "xwayland",
    "gnome-keyring-daemon", "polkitd", "upowerd", "mintreport-tray", "nm-applet",
    "blueman-applet", "xfsettingsd", "xfconfd", "wrapper-2.0", "xapp-sn-watcher",
    "xfce4-screensaver", "xiccd", "at-spi", "evolution-alarm-notify",
    "respiro",           # nunca frear a si mesmo
}


@dataclass
class Regras:
    proteger_foco: bool = True
    frear_atras: bool = True
    pausar_dormente: bool = False          # congelar é mais agressivo: só se a pessoa ligar
    desfazer_ao_sair: bool = True
    min_freio_mb: int = 350                # só freia apps com pelo menos este peso
    min_pausa_s: int = 900                 # só pausa o que está parado há 15 min
    limiar_freio: float = 12.0             # PSI full avg10 a partir do qual o freio entra
    limiar_soltar: float = 6.0             # abaixo disto, com histerese, solta o freio


@dataclass
class Decisao:
    when: float
    action: str        # proteger | frear | pausar | soltar | desfazer
    app: str
    motivo: str


@dataclass
class Estado:
    foco_key: str = ""
    foco_desde: float = 0.0
    ultimo_foco: dict[str, float] = field(default_factory=dict)
    freios: dict[str, float] = field(default_factory=dict)   # key → quando entrou
    protegido: str = ""
    decisoes: list[Decisao] = field(default_factory=list)
    feitos: list[Decisao] = field(default_factory=list)     # o que realmente foi aplicado


def _nome(app: App) -> str:
    return "".join(ch for ch in app.label.lower() if ch.isalnum())


def pode_mexer(app: App) -> bool:
    low = (app.label + " " + app.key).lower()
    if app.kind != "app" or not app.controllable:
        return False
    return not any(n in low for n in NUNCA_MEXER)


class Director:
    """Chamado a cada varredura; devolve as decisões tomadas neste ciclo."""

    def __init__(self, manager: Manager, rules: Regras | None = None) -> None:
        self.m = manager
        self.r = rules or Regras()
        self.st = Estado()

    # ───────────── entrada ─────────────
    def step(self, snap: Snapshot, janelas: list[dict]) -> list[Decisao]:
        """snap: medidas; janelas: [{pid, titulo, ativa}] da área de trabalho."""
        agora = time.time()
        self._ler_foco(snap, janelas, agora)
        novas: list[Decisao] = []
        pressao = snap.mem_psi.full_avg10

        # 1. proteger o app em foco
        if self.r.proteger_foco:
            foco = self._app_do_foco(snap)
            if foco is not None and foco.key != self.st.protegido and pode_mexer(foco):
                r = self.m.protect(foco, low_mb=min(max(int(foco.mb * 0.6), 96), 768), swap_mb=32)
                if r.ok:
                    self.st.protegido = foco.key
                    self.st.feitos.append(Decisao(agora, "proteger", foco.label,
                                         "é o app em foco: sai por último e não vai para o swap"))

        # 2. frear o pesado atrás quando o sistema aperta
        if self.r.frear_atras and pressao >= self.r.limiar_freio:
            alvo = self._candidato_freio(snap)
            if alvo is not None and alvo.key not in self.st.freios:
                r = self.m.brake(alvo, high_mb=max(200, int(alvo.mb * 0.65)))
                if r.ok:
                    self.st.freios[alvo.key] = agora
                    self.st.feitos.append(Decisao(agora, "frear", alvo.label,
                                         f"está pesando ({alvo.mb:.0f} MB) e não está em uso"))

        # 3. soltar o freio quando o apuro passa, quando o app volta a ser usado,
        #    ou quando o prazo de segurança do freio vence
        expirados = [k for k, t in self.m.brake_until.items() if t <= agora]
        for key in expirados:
            app = next((a for a in snap.apps if a.key == key), None)
            if app is not None and self.m.unbrake(app).ok:
                self.st.freios.pop(key, None)
                self.st.feitos.append(Decisao(agora, "soltar", app.label, "prazo de segurança do freio venceu"))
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
                        motivo = "voltou a ser usado" if key == self.st.foco_key else "o aperto passou"
                        self.st.feitos.append(Decisao(agora, "soltar", app.label, motivo))

        # 4. pausar o que está dormindo (só se permitido)
        if self.r.pausar_dormente:
            for a in snap.apps:
                if not pode_mexer(a) or a.key == self.st.foco_key or a.frozen or a.mb < 150:
                    continue
                parado = agora - self.st.ultimo_foco.get(a.key, agora)
                if parado >= self.r.min_pausa_s and self._esta_parado(a):
                    r = self.m.pause(a)
                    if r.ok:
                        self.st.feitos.append(Decisao(agora, "pausar", a.label,
                                             f"parado há {parado / 60:.0f} min — acorda sozinho ao usar"))

        self.st.decisoes.extend(novas)
        del self.st.decisoes[:-200]
        return novas

    def encerrar(self) -> None:
        """Ao fechar o Respiro: devolve o sistema ao estado anterior."""
        if self.r.desfazer_ao_sair:
            self.m.undo_last()

    def resumo(self) -> list[Decisao]:
        """Últimas decisões aplicadas (para a janela mostrar o que ele fez por você)."""
        return self.st.feitos[-6:][::-1]

    # ───────────── auxiliares ─────────────
    def _ler_foco(self, snap: Snapshot, janelas: list[dict], agora: float) -> None:
        ativa = next((j for j in janelas if j.get("ativa")), None)
        if not ativa:
            return
        pid = ativa.get("pid") or 0
        app = next((a for a in snap.apps if pid in a.pids), None)
        if app is None:
            # o pid da janela pode ser o de um processo-filho; tenta pelo título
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
                 and a.key not in self.st.freios and not a.frozen]
        return max(cands, key=lambda a: a.mb, default=None)

    @staticmethod
    def _esta_parado(app: App) -> bool:
        """Todos os processos do app dormindo e sem uso de CPU no último instante."""
        for p in app.procs:
            try:
                with open(f"/proc/{p.pid}/stat") as f:
                    estado = f.read().rsplit(")", 1)[-1].split()[0]
            except OSError:
                continue
            if estado not in ("S", "T", "t"):
                return False
        return True


# ───────────── janelas (X11) ─────────────
def janelas_ativas() -> list[dict]:
    """Lê as janelas da área de trabalho (X11). Devolve [] sem servidor gráfico."""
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


# ───────────── frase de estado ─────────────
def frase(s: Snapshot, foco: str | None) -> str:
    p = max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6)
    io = s.io_psi.full_avg10
    if p >= 35:
        return "O sistema está travando por falta de memória."
    if p >= 12:
        return "A memória está apertando."
    if io >= 15:
        return "O disco está atrasando tudo."
    if foco:
        return f"{foco} está protegido."
    return "Tudo respirando."


def decisoes_recentes(d: Director) -> list[tuple[str, str]]:
    """(frase, tipo) do que o condutor fez recentemente, para mostrar na janela."""
    nomes = {"proteger": "protegido", "frear": "freado", "soltar": "soltou", "pausar": "pausado"}
    return [(f"{nomes.get(x.action, x.action)}: {x.app}", x.action) for x in d.resumo()]
