"""Tray icon via StatusNotifierItem (open standard, no extra package).

Why not `Gtk.StatusIcon`: on this machine (XFCE 4.18) the icon does embed in the tray
(`is_embedded() == True`, GtkPlug type), but the panel does not paint the content — measured with
a screenshot. SNI is the path supported by XFCE, KDE, GNOME (extension), LXQt and
Wayland bars; the panel fetches the properties over D-Bus and draws them.

The drawing is ours (Cairo): a pulse with an open ring + core, which changes color with the
state. The menu uses `com.canonical.dbusmenu`.
"""
from __future__ import annotations

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from .bandeja_x11 import desenhar as _desenhar  # noqa: E402


def _argb_para_rgba(surf: cairo.ImageSurface) -> tuple[bytes, int, int]:
    """The panel expects RGBA; Cairo hands out BGRA (native) — swap B and R."""
    largura = surf.get_width()
    altura = surf.get_height()
    dados = bytes(surf.get_data())
    stride = surf.get_stride()
    saida = bytearray(stride * altura)
    for y in range(altura):
        base = y * stride
        for x in range(0, largura * 4, 4):
            saida[base + x] = dados[base + x + 2]
            saida[base + x + 1] = dados[base + x + 1]
            saida[base + x + 2] = dados[base + x]
            saida[base + x + 3] = dados[base + x + 3]
    return bytes(saida[:largura * altura * 4]), largura, altura


_XML_ITEM = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orient" type="s" direction="in"/></method>
    <signal name="NewIcon"/>
    <signal name="NewStatus"><arg type="s"/></signal>
    <signal name="NewToolTip"/>
    <signal name="NewTitle"/>
  </interface>
</node>
"""

_XML_MENU = """
<node>
  <interface name="com.canonical.dbusmenu">
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <signal name="ItemActivationRequested"><arg name="id" type="i"/><arg name="timestamp" type="u"/></signal>
    <signal name="LayoutUpdated"><arg name="revision" type="u"/><arg name="parentId" type="i"/></signal>
  </interface>
</node>
"""


class _ITens:
    """Menu items, one per action. Fixed ids so the panel remembers what is what."""
    ITENS = [
        (1, "Open Stillpoint", "abrir"),
        (2, "Look after it automatically", "auto"),
        (3, None, None),
        (4, "Release everything now", "soltar"),
        (5, None, None),
        (6, "Quit", "sair"),
    ]


class _Menu:
    """Right-click menu, in the com.canonical.dbusmenu format."""

    def __init__(self, acoes: dict) -> None:
        self.acoes = acoes
        self.revisao = 1

    def registrar(self, conexao) -> None:
        info = Gio.DBusNodeInfo.new_for_xml(_XML_MENU)
        conexao.register_object("/MenuBar", info.interfaces[0], self._chamada, None, None)

    def _layout_item(self, iid: int, texto: str | None):
        props = {"enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        if texto is None:
            props["type"] = GLib.Variant("s", "separator")
        else:
            props["label"] = GLib.Variant("s", texto)
        return (iid, props, [])

    def _layout(self, profundo: bool):
        filhos = [self._layout_item(i, t) for i, t, _ in _ITens.ITENS]
        if profundo:
            filhos = self._variantes(filhos)
        return (0, {"children-display": GLib.Variant("s", "submenu"), "visible": GLib.Variant("b", True)},
                filhos if profundo else [])

    @staticmethod
    def _variantes(filhos):
        # (i a{sv} av) — the third field is a list of variants
        return [GLib.Variant("(ia{sv}av)", (i, p, [])) for i, p, _ in filhos]

    def _chamada(self, conexao, _rem, _cam, _iface, metodo, params, inv):
        if metodo == "GetLayout":
            inv.return_value(GLib.Variant("(u(ia{sv}av))",
                                          (self.revisao, self._layout(True))))
        elif metodo == "GetGroupProperties":
            ids, _nomes = params.unpack()
            lista = [(i, self._layout_item(i, t)[1]) for i, t, _ in _ITens.ITENS
                     if not ids or i in ids]
            inv.return_value(GLib.Variant("(a(ia{sv}))", (lista,)))
        elif metodo == "AboutToShow":
            inv.return_value(GLib.Variant("(b)", (False,)))
        elif metodo == "Event":
            iid, evento, _dados, _ts = params.unpack()
            if evento == "clicked":
                for i, _t, acao in _ITens.ITENS:
                    if i == iid and acao:
                        GLib.idle_add(self.acoes[acao])
                        break
            inv.return_value(None)
        else:
            inv.return_value(None)


class _ItemSNI:
    """The object the tray queries: identity, current drawing and clicks."""

    def __init__(self, on_abrir, on_menu) -> None:
        self.on_abrir = on_abrir
        self.on_menu = on_menu
        self.estado = "calmo"
        self.dica = "keeping memory at ease"
        self._png: bytes | None = None
        self._png_estado = ""

    def _bitmap(self) -> bytes:
        if self._png is None or self._png_estado != self.estado:
            self._png, _w, _h = _argb_para_rgba(_desenhar(self.estado, 32, escala=2))
            self._png_estado = self.estado
        return self._png

    def props(self, _c=None, _rem=None, _cam=None, _iface=None, prop=None, *_rest):
        png = self._bitmap()
        tabela = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "Stillpoint"),
            "Title": GLib.Variant("s", "Stillpoint"),
            "Status": GLib.Variant("s", "Active"),
            "IconName": GLib.Variant("s", "stillpoint"),
            "IconPixmap": GLib.Variant("a(iiay)", [(32, 32, list(png))]),
            "OverlayIconName": GLib.Variant("s", ""),
            "AttentionIconName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)",
                                    ("Stillpoint", [], f"Stillpoint — {self.dica}", "click to open")),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", "/MenuBar"),
        }
        if prop:
            return tabela.get(prop, GLib.Variant("s", ""))
        return tabela

    def on_method(self, _c, _rem, _cam, _iface, metodo, _params, inv):
        if metodo in ("Activate", "SecondaryActivate"):
            self.on_abrir()
        elif metodo == "ContextMenu":
            self.on_menu()
        inv.return_value()


class Tray:
    """Stillpoint tray icon. `on_auto`/`on_soltar` act on the open window."""

    def __init__(self, on_abrir, on_auto, on_soltar, on_sair) -> None:
        self.estado = "calmo"
        self.dica = "keeping memory at ease"
        self.ativo = False
        self.motivo = ""
        self.nome = f"org.stillpoint.StillpointP{__import__('os').getpid()}"
        self._item = _ItemSNI(on_abrir, lambda: None)
        self._menu = _Menu({"abrir": on_abrir, "auto": on_auto,
                            "soltar": on_soltar, "sair": on_sair})
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            info = Gio.DBusNodeInfo.new_for_xml(_XML_ITEM)
            self._bus.register_object("/StatusNotifierItem", info.interfaces[0],
                                      self._item.on_method, self._item.props, None)
            self._menu.registrar(self._bus)
            Gio.bus_own_name_on_connection(self._bus, self.nome, 0, self._no_bus, None)
        except Exception as e:      # the tray is an accessory: it never takes Stillpoint down
            self.motivo = f"{type(e).__name__}: {e}"

    def _no_bus(self, conexao, nome) -> None:
        try:
            proxy = Gio.DBusProxy.new_sync(conexao, Gio.DBusProxyFlags.NONE, None,
                                           "org.kde.StatusNotifierWatcher",
                                           "/StatusNotifierWatcher",
                                           "org.kde.StatusNotifierWatcher", None)
            proxy.call_sync("RegisterStatusNotifierItem", GLib.Variant("(s)", (nome,)),
                            0, -1, None)
            self.ativo = True
            GLib.timeout_add(700, self._anunciar)
        except Exception as e:
            self.motivo = f"no tray: {e}"

    def _anunciar(self) -> bool:
        self._emitir("NewIcon")
        self._emitir("NewStatus", GLib.Variant("(s)", ("Active",)))
        self._emitir("NewToolTip")
        return False

    def _emitir(self, sinal: str, args=None) -> None:
        try:
            self._bus.emit_signal(None, "/StatusNotifierItem",
                                  "org.kde.StatusNotifierItem", sinal, args)
        except Exception:
            pass

    def atualizar(self, estado: str, texto: str) -> None:
        self.dica = texto or self.dica
        self._item.dica = self.dica
        if estado != self.estado:
            self.estado = estado
            self._item.estado = estado
            self._emitir("NewIcon")
        self._emitir("NewToolTip")

    def fechar(self) -> None:
        try:
            Gio.bus_unown_name(self.nome)
        except Exception:
            pass
