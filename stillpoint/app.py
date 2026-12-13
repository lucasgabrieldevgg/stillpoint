"""Entrada do Stillpoint: janela + bandeja, tudo num único processo e sem privilégios.

Regra de ouro: o que o Stillpoint muda na memória dos apps é devolvido ao sair — inclusive se
o programa for fechado à força (um serviço systemd de usuário faz a limpeza).
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import fonts  # noqa: E402

APP_ID = "dev.marcia.stillpoint"
VERSION = "0.1.0"
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "stillpoint")


def _guard_path() -> str:
    return os.path.join(STATE_DIR, "ajustes.tsv")


def salvar_estado() -> None:
    """Guarda os valores atuais dos cgroups dos apps antes de aplicar qualquer coisa."""
    from .collector import save_levels, scan_apps
    os.makedirs(STATE_DIR, exist_ok=True)
    save_levels(scan_apps(), _guard_path())


def instalar_limpeza() -> bool:
    """Unidade temporária do systemd (só do usuário) que devolve os ajustes mesmo se o
    Stillpoint morrer de repente. Não exige senha e desaparece depois de rodar."""
    guard = _guard_path()
    if not os.path.exists(guard):
        return False
    script = os.path.join(STATE_DIR, "restaurar.py")
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(script, "w", encoding="utf-8") as f:
        f.write(
            "import os, sys\n"
            f"sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})\n"
            "from stillpoint.collector import load_levels, write\n"
            "for _key, cg, nome, valor in load_levels(sys.argv[1]):\n"
            "    write(f'/sys/fs/cgroup{cg}/{nome}', valor)\n"
        )
    fim = f"stillpoint-limpar-{os.getpid()}"
    try:
        r = subprocess.run(
            ["systemd-run", "--user", "--unit", fim, "--on-active=2s", "--collect", "--quiet",
             sys.executable, script, guard],
            capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _ja_rodando() -> bool:
    """Já existe um Stillpoint deste usuário rodando? Compara o nome do processo
    (não a linha de comando: o Stillpoint pode ser lançado por um interpretador Python)."""
    try:
        r = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "stillpoint"],
                           capture_output=True, text=True, timeout=5)
        pids = {int(x) for x in r.stdout.split() if x.isdigit()}
        pids.discard(os.getpid())
        return bool(pids)
    except (OSError, subprocess.SubprocessError):
        return False


def _traz_para_frente() -> None:
    """Atalho/apelido do menu de aplicativos com o Stillpoint na bandeja: mostra a janela."""
    try:
        subprocess.run(["gdbus", "call", "--session", "-d", APP_ID, "-o", "/" + APP_ID.replace(".", "/"),
                        "-m", "org.freedesktop.Application.Activate", "{}"],
                       capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _montar_bandeja(app) -> None:
    if getattr(app, "bandeja", None) is not None:
        return

    def abrir():
        w = app.get_active_window()
        if w is not None:
            w.show_all(); w.present()

    def auto():
        w = app.get_active_window()
        if w is not None:
            w.sw_auto.set_active(True)

    def soltar():
        w = app.get_active_window()
        if w is not None:
            w.manager.undo_last()
            w.toast("Tudo solto: os apps voltaram ao normal.", "accent")

    def sair():
        app.quit()

    from .tray import Tray
    app.bandeja = Tray(abrir, auto, soltar, sair)
    if getattr(app.bandeja, "ativo", False) is False and app.bandeja.motivo:
        # Sem bandeja: avisamos na janela em vez de deixar a usuária caçando o ícone.
        GLib.idle_add(_avisar_sem_bandeja, app)


def _avisar_sem_bandeja(app):
    w = app.get_active_window()
    if w is not None and hasattr(w, "toast"):
        w.toast("Não achei a bandeja do painel; use a janela normalmente.", "warn")
    return False


def main(argv: list[str]) -> int:
    hidden = "--oculto" in argv
    if "--diagnostico" in argv:
        from .collector import snapshot
        s = snapshot()
        print(f"memoria: {s.mem.available_kb // 1024} MB disponiveis de {s.mem.total_kb // 1024} MB")
        print(f"trava memoria (full avg10) {s.mem_psi.full_avg10:.1f}% | disco {s.io_psi.full_avg10:.1f}%")
        for a in s.apps[:12]:
            marca = "gerenciavel" if a.controllable else ""
            print(f"  {a.label[:30]:30} {a.mb:8.1f} MB  {a.kind:8} {marca}")
        return 0

    # Uma instância só: abrir de novo só traz a janela de volta (e o ícone da bandeja
    # continua sendo o mesmo).
    if _ja_rodando():
        if not hidden:
            _traz_para_frente()
        return 0

    # o processo passa a se chamar "stillpoint" (para o teste acima e para o monitor do sistema)
    try:
        import ctypes
        ctypes.CDLL(None).prctl(15, b"stillpoint", 0, 0, 0)   # PR_SET_NAME
    except Exception:
        pass

    fonts.activate()
    # O tema (cores, fontes, botões) precisa entrar na tela antes da janela existir.
    try:
        from . import theme as _theme
        _theme.load_css(Gdk.Screen.get_default())
    except Exception as e:
        print("[stillpoint] css nao carregou:", e, file=sys.stderr)
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def on_activate(_app):
        _montar_bandeja(_app)
        win = _app.get_active_window()
        if win is None:
            from .ui import Window
            salvar_estado()
            instalar_limpeza()
            win = Window(_app)
            win.connect("delete-event", _on_close)
            _app.win = win
            win.bandeja = getattr(_app, "bandeja", None)
        win.show_all()
        win.present()

    def _on_close(win, _ev):
        win.hide()          # fechar a janela deixa o Stillpoint na bandeja
        return True

    def on_shutdown(_app):
        try:
            from .ui import Window
            for w in _app.get_windows():
                if isinstance(w, Window):
                    if w.auto:
                        w.diretor.encerrar()
                    w.manager.undo_last()
        except Exception:
            pass
        return None

    def on_command_line(_app, cmdline):
        on_activate(_app)
        return 0

    app.connect("activate", on_activate)
    app.connect("command-line", on_command_line)
    app.connect("shutdown", on_shutdown)
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    return app.run(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
