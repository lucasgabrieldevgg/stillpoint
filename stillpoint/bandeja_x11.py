"""Ícone na bandeja do XFCE sem depender do Gtk.StatusIcon.

Motivo (medido nesta máquina, XFCE 4.18): o `Gtk.StatusIcon` se embute no painel
(`is_embedded() == True`, tipo GtkPlug), mas o painel não pinta o conteúdo: o plug fica
com 20×20 na tela e nada aparece. Em vez de brigar com o widget interno do GTK, o Stillpoint
desenha a própria janelinha 22×22 e se "planta" no mesmo tray XEmbed, com o mesmo
protocolo do tray (dono de `_NET_SYSTEM_TRAY_S0` → mensagem MANAGER → XEMBED_EMBEDDED).

O desenho é feito com Cairo e mostrado num Gtk.Image: o painel corta exatamente o que
desenhamos, sem tema no meio.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import math
import os
import struct

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
from gi.repository import Gdk, GdkX11, GLib, Gtk  # noqa: E402

from . import theme  # noqa: E402

TAMANHO = 22

_XEMBED_EMBEDDED = 0
_XEMBED_WINDOW_DEACTIVATE = 1
_XEMBED_WINDOW_ACTIVATE = 2
_XEMBED_FOCUS_IN = 4
_XEMBED_FOCUS_OUT = 5

_COR_ESTADO = {"calmo": theme.C.accent, "atencao": theme.C.accent, "travando": theme.C.warn}


def desenhar(estado: str, tamanho: int = TAMANHO, escala: float = 1.0) -> cairo.ImageSurface:
    """Um pulso: anel aberto (respiração) + núcleo. Sem emoji e sem tema de ícones.

    `escala` só amplia o traço (para o desenho de 32 px da bandeja ficar com a mesma
    proporção visual do de 22 px).
    """
    s = tamanho
    sup = cairo.ImageSurface(cairo.FORMAT_ARGB32, s, s)
    cr = cairo.Context(sup)
    cor = _COR_ESTADO.get(estado, theme.C.accent)
    cx = cy = s / 2
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    # anel de trilha (bem discreto, para o ícone existir mesmo em fundo claro)
    cr.set_source_rgba(1, 1, 1, 0.16)
    cr.set_line_width(max(1.8, s * 0.10 * escala))
    cr.arc(cx, cy, s * 0.33, 0, 2 * math.pi)
    cr.stroke()
    # arco de estado
    varredura = {"calmo": 0.42, "atencao": 0.70, "travando": 1.0}.get(estado, 0.42)
    cr.set_source_rgb(*cor)
    cr.set_line_width(max(1.8, s * 0.10 * escala))
    cr.arc(cx, cy, s * 0.33, -math.pi / 2, -math.pi / 2 + 2 * math.pi * varredura)
    cr.stroke()
    cr.arc(cx, cy, s * 0.11, 0, 2 * math.pi)
    cr.fill()
    sup.flush()
    return sup


class _X:
    """Só as funções Xlib de que o tray precisa (via ctypes, nada de pacote novo)."""

    def __init__(self) -> None:
        self.x = ctypes.CDLL(ctypes.util.find_library("X11"))
        self.d = None
        self.lib = self.x
        self.x.XOpenDisplay.restype = ctypes.c_void_p
        self.x.XInternAtom.restype = ctypes.c_ulong
        self.x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        self.x.XGetSelectionOwner.restype = ctypes.c_ulong
        self.x.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                      ctypes.c_long, ctypes.c_void_p]
        self.x.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
        self.x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.x.XReparentWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                           ctypes.c_int, ctypes.c_int]
        self.x.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]

    def abrir(self) -> bool:
        """Abre o display X (o GDK já abriu um; usamos o mesmo servidor, por ctypes)."""
        if self.d:
            return True
        self.d = ctypes.c_void_p(self.x.XOpenDisplay(None))
        return bool(self.d)

    def chamar(self, nome: str, *args):
        return getattr(self.x, nome)(*args)

    def atomo(self, nome: str):
        return self.x.XInternAtom(self.d, nome.encode(), False)

    def dono_do_tray(self) -> int:
        return self.x.XGetSelectionOwner(self.d, self.atomo("_NET_SYSTEM_TRAY_S0"))


class Bandeja:
    """Ícone clicável na bandeja, desenhado por nós.

    on_abrir: clique esquerdo; on_menu: clique direito (recebe o evento para abrir menu).
    """

    def __init__(self, on_abrir, on_menu=None) -> None:
        self.on_abrir = on_abrir
        self.on_menu = on_menu
        self.estado = "calmo"
        self._t = _X()
        self.display_x = None
        self.janela: Gtk.Window | None = None
        self.imagem: Gtk.Image | None = None
        self.embutido = False
        self.motivo = ""
        self._tentar()

    # ───────────── montagem ─────────────
    def _tentar(self) -> None:
        if Gdk.Display.get_default() is None:
            self.motivo = "sem servidor gráfico"
            return
        if not self._t.abrir():
            self.motivo = "não consegui falar com o X11"
            return
        dono = self._t.dono_do_tray()
        if not dono:
            self.motivo = "não há bandeja (tray) aberta agora"
            GLib.timeout_add_seconds(20, self._rever)
            return
        self._construir()

    def _rever(self) -> bool:
        """Se a bandeja aparecer depois (painel reiniciou), entra sem reiniciar o Stillpoint."""
        if self.janela is None:
            self._tentar()
        return self.janela is None

    def _construir(self) -> None:
        # Apelido obrigatório: o painel do XFCE (libwnck) ignora janelas sem tipo/nome.
        self.janela = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.janela.set_decorated(False)
        self.janela.set_skip_taskbar_hint(True)
        self.janela.set_skip_pager_hint(True)
        self.janela.set_accept_focus(False)
        self.janela.set_keep_above(False)
        self.janela.set_focus_on_map(False)
        self.janela.set_skip_pager_hint(True)
        self.janela.stick()
        self.janela.set_resizable(False)
        self.janela.set_default_size(TAMANHO, TAMANHO)
        self.imagem = Gtk.Image()
        self.janela.add(self.imagem)
        self.janela.set_title("Stillpoint")
        self.janela.set_role("stillpoint-bandeja")
        self.janela.set_wmclass("stillpoint", "Stillpoint")
        self.janela.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        # o tray do XFCE desenha por desvio de redirecionamento (direto no nosso buffer)
        self.janela.connect_after("realize", self._apos_realize)
        self.janela.connect("button-press-event", self._clique)
        self.janela.realize()
        self.janela.show_all()
        GLib.timeout_add(300, self._plantar)

    def _apos_realize(self, janela) -> None:
        """Depois que a janela existe, aceitamos ser embutidos (o tray usa XEMBED)."""
        try:
            gdk_win = janela.get_window()
            if hasattr(gdk_win, "set_pass_through"):
                gdk_win.set_pass_through(False)
        except Exception as e:
            print('[bandeja] aviso no realize:', e, flush=True)

    def _plantar(self) -> bool:
        """Pede ao dono do tray para embutir a nossa janela (protocolo XEmbed)."""
        try:
            gdk_win = self.janela.get_window()
            if gdk_win is None:
                return False
            d = self._t.d
            dono = self._t.dono_do_tray()
            print('[bandeja] dono do tray:', hex(dono), 'janela:', hex(gdk_win.get_xid()),
                  'tipo:', self.janela.get_type_hint() if hasattr(self.janela,'get_type_hint') else '?', flush=True)
            if not dono:
                self.motivo = "bandeja fechou"
                return False
            tipo = self._t.atomo("_NET_SYSTEM_TRAY_OPCODE")
            # XClientMessageEvent com o layout de 64 bits (display_vazio, window, ...)
            class ClientMessage(ctypes.Structure):
                _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                            ("send_event", ctypes.c_int), ("display_vazio", ctypes.c_ulong),
                            ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                            ("format", ctypes.c_int), ("l", ctypes.c_long * 5)]

            ev = ClientMessage()
            ev.type = 33               # ClientMessage
            # XSendEvent entrega no campo "window" do evento; o painel lê "display" (unused)
            # — as duas posições recebem o dono para funcionar em qualquer leitura.
            ev.window = dono
            ev.message_type = tipo
            ev.format = 32
            ev.display_vazio = dono    # alias seguro para quem lê e->display
            ev.l[0] = 0                # CurrentTime
            ev.l[1] = 0                # SYSTEM_TRAY_REQUEST_DOCK
            ev.l[2] = gdk_win.get_xid()
            res = self._t.x.XSendEvent(d, dono, False, 0, ctypes.byref(ev))
            self._t.x.XSync(d, False)
            print('[bandeja] dock enviado, retorno', res, flush=True)
            GLib.timeout_add(600, self._conferir)
        except Exception as e:      # nunca derrubar o Stillpoint por causa do ícone
            self.motivo = f"falha ao plantar: {e}"
        return False

    def _conferir(self) -> bool:
        """O tray devolve o embutimento via _XEMBED_EMBEDDED; conferimos pela janela."""
        try:
            gdk_win = self.janela.get_window()
            xid = gdk_win.get_xid()
            raiz = ctypes.c_ulong(0)
            pai = 0
            try:
                d = self._t.d
                raiz = ctypes.c_ulong(0)
                pai_c = ctypes.c_ulong()
                filhos = ctypes.POINTER(ctypes.c_ulong)()
                n = ctypes.c_uint()
                if not hasattr(self._t.x, "_qtree_pronto"):
                    self._t.x.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                                     ctypes.POINTER(ctypes.c_ulong),
                                                     ctypes.POINTER(ctypes.c_ulong),
                                                     ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                                                     ctypes.POINTER(ctypes.c_uint)]
                    self._t.x._qtree_pronto = True
                self._t.x.XQueryTree(d, xid, ctypes.byref(raiz), ctypes.byref(pai_c),
                                     ctypes.byref(filhos), ctypes.byref(n))
                self._t.x.XFree(filhos)
                pai = pai_c.value
            except Exception:
                pai = 0
            self.embutido = bool(pai) and pai != raiz
            if not self.embutido:
                self.motivo = "a bandeja não aceitou o ícone"
        except Exception:
            self.embutido = False
        self.pintar(self.estado)
        return False

    # ───────────── desenho e cliques ─────────────
    def pintar(self, estado: str) -> None:
        if self.imagem is None:
            return
        sup = desenhar(estado, TAMANHO)
        pb = Gdk.pixbuf_get_from_surface(sup, 0, 0, TAMANHO, TAMANHO)
        self.imagem.set_from_pixbuf(pb)
        self.janela.resize(TAMANHO, TAMANHO)
        win = self.janela.get_window()
        if win is not None:
            win.raise_()

    def atualizar(self, estado: str, dica: str = "") -> None:
        if estado != self.estado:
            self.estado = estado
            self.pintar(estado)
        self.janela and self.janela.set_tooltip_text(dica or f"Stillpoint — {estado}")

    def _clique(self, _janela, evento) -> bool:
        if evento.button == 1:
            self.on_abrir()
            return True
        if evento.button == 3 and self.on_menu is not None:
            self.on_menu()
            return True
        return False

    def fechar(self) -> None:
        if self.janela is not None:
            self.janela.destroy()
            self.janela = None


# ───────────── alternativa: StatusNotifierItem (para bandejas modernas) ─────────────
if __name__ == "__main__":
    pass
