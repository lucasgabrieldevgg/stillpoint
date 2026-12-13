"""Stillpoint main window — hand-drawn (GTK3 + Cairo), no system theme.

Visual thesis: "what is squeezing your computer". A big stall gauge (PSI) breathes in a ring,
memory becomes a thin honest strip, and apps appear as rows with a real PSS bar
and one main action per row. A single accent color (mint). No decoration.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("cairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

from . import theme  # noqa: E402
from .collector import App, Snapshot, snapshot, ProcCache, UNLIMITED  # noqa: E402
from .director import Director, Regras, decisoes_recentes, janelas_ativas  # noqa: E402
from .manager import Manager  # noqa: E402
from .essenciais import is_never_touch, is_signal

MB = 1 << 20


def gb(kb: int | float) -> str:
    v = kb / 1024 / 1024
    if v >= 10:
        return f"{v:.1f} GB"
    if v >= 1:
        return f"{v:.2f} GB"
    return f"{kb / 1024:.0f} MB"


def mb(kb: int | float) -> str:
    v = kb / 1024
    return f"{v:.0f} MB" if v < 1000 else f"{v / 1024:.1f} GB"


class Gauge(Gtk.DrawingArea):
    """Pressure ring: how much the system is stalling right now."""

    def __init__(self) -> None:
        super().__init__()
        self.value = 0.0     # 0–100
        self.pulse = 0.0     # 0–1 "breathing" animation
        self.avail = 0
        self.total = 0
        self.swap_pct = 0.0
        self.disk_pct = 0.0
        self.set_size_request(212, 224)
        self._tick = 0
        GLib.timeout_add(80, self._animate)

    def _animate(self) -> bool:
        self._tick += 1
        # slow breathing (1 cycle ~ 3.2 s), amplitude proportional to the pressure
        self.pulse = 0.5 + 0.5 * math.sin(self._tick * 0.08)
        self.queue_draw()
        return True

    def update(self, s: Snapshot) -> None:
        self.value = max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6)
        self.avail = s.mem.available_kb
        self.total = s.mem.total_kb
        self.swap_pct = s.mem.swap_pct
        self.disk_pct = s.io_psi.full_avg10
        self.queue_draw()

    def _text(self, cr, x, y, txt, size, color, weight=1, family="Inter", anchor="middle"):
        cr.select_font_face(family, 0, weight)
        cr.set_font_size(size)
        ext = cr.text_extents(txt)
        if anchor == "middle":
            x -= ext.width / 2 + ext.x_bearing
        elif anchor == "end":
            x -= ext.width + ext.x_bearing
        cr.set_source_rgb(*color)
        cr.move_to(x, y)
        cr.show_text(txt)
        return ext

    def do_draw(self, cr) -> None:
        w, h = self.get_allocated_width(), self.get_allocated_height()
        cx, cy, r = w / 2, (h - 14) / 2, min(w, h - 14) / 2 - 26
        v = max(0.0, min(100.0, self.value))
        color = theme.pressure_color(v)

        # track
        cr.set_line_width(14)
        cr.set_line_cap(1)
        cr.set_source_rgb(*theme.with_alpha(theme.C.border, 1.0))
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.stroke()

        # breathing halo (only when there is pressure)
        if v > 3:
            halo = theme.with_alpha(color, 0.07 + 0.10 * self.pulse * min(1.0, v / 40))
            cr.set_source_rgb(*halo)
            cr.arc(cx, cy, r - 2, 0, 2 * math.pi)
            cr.set_line_width(22)
            cr.stroke()

        # value arc (starts at the top, clockwise)
        frac = v / 100.0
        start = -math.pi / 2
        cr.set_source_rgb(*color)
        cr.set_line_width(14)
        if frac > 0.002:
            cr.arc(cx, cy, r, start, start + 2 * math.pi * frac)
            cr.stroke()
        # rounded tip
        ex = cx + r * math.cos(start + 2 * math.pi * frac)
        ey = cy + r * math.sin(start + 2 * math.pi * frac)
        if frac > 0.002:
            cr.arc(ex, ey, 7, 0, 2 * math.pi)
            cr.fill()

        # big number
        estado = "no stalls" if v < 5 else "light" if v < 15 else "watch" if v < 35 else "stalling"
        disp = gb(self.avail)
        # center text: the whole block is centered in the ring (not each line)
        linhas = [(f"{v:.0f}%", 40, theme.C.text, 1, "Inter"),
                  (estado, 11, color, 0, "Inter")]
        alturas = [t * 0.92 for (_, t, *_r) in linhas]     # approximate height of each line
        total = sum(alturas) + 10 * (len(linhas) - 1)
        y = cy - total / 2
        for (txt, tam, cor, peso, fam), alt in zip(linhas, alturas):
            y += alt
            self._text(cr, cx, y, txt, tam, cor, weight=peso, family=fam)
            y += 10
        # the word sits just above the number + state block (no longer in the middle of it)
        self._text(cr, cx, cy - total / 2 - 9, "stalling now", 10, theme.C.text_dim, family="Inter Display")
        self._text(cr, cx, cy + r + 16, f"{disp} free of {gb(self.total)}", 11, theme.C.text_muted)

    do_draw = do_draw


class Spark(Gtk.DrawingArea):
    """Tiny stall history (last ~2 min), so a single blink does not judge it."""

    def __init__(self) -> None:
        super().__init__()
        self.values: list[float] = []
        self.set_size_request(-1, 40)

    def push(self, v: float) -> None:
        self.values.append(v)
        del self.values[:-150]
        self.queue_draw()

    def do_draw(self, cr) -> None:
        w, h = self.get_allocated_width(), self.get_allocated_height()
        if len(self.values) < 2:
            return
        n = len(self.values)
        step = w / max(1, n - 1)
        cr.set_line_width(1.6)
        cr.set_line_cap(1)
        cr.set_source_rgb(*theme.C.border)
        cr.move_to(0, h - 6)
        cr.line_to(w, h - 6)
        cr.stroke()
        pts = [(i * step, h - 6 - (min(100.0, v) / 100.0) * (h - 10)) for i, v in enumerate(self.values)]
        cr.set_source_rgb(*theme.pressure_color(max(self.values[-10:] or [0])))
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.stroke()


class AppRow(Gtk.Box):
    """App row: name, real memory, bar, state and the main action."""

    @staticmethod
    def _eye_icon(cor: str):
        try:
            loader = GdkPixbuf.PixbufLoader()
            loader.write(theme.SVG_OLHO.format(cor=cor).encode())
            loader.close()
            return Gtk.Image.new_from_pixbuf(loader.get_pixbuf())
        except Exception:
            return None

    def __init__(self, app: App, on_action, max_mb: float, on_eye=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.get_style_context().add_class("approw")
        self.app = app
        from .manager import Manager
        self._scopeable = Manager().scopeable(app) or self._ja_separado(app)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.pack_start(top, False, False, 0)

        nome = Gtk.Label(label=app.label, xalign=0)
        nome.get_style_context().add_class("appname")
        nome.set_ellipsize(3)
        top.pack_start(nome, True, True, 0)

        estado = Gtk.Label(label="")
        estado.get_style_context().add_class("pill")
        estado.get_style_context().add_class("apppill")
        self.pill = estado
        if app.frozen:
            estado.set_text("paused")
            estado.get_style_context().add_class("frozen")
        elif app.applied.get("high", UNLIMITED) != UNLIMITED:
            estado.set_text("braked")
            estado.get_style_context().add_class("warn")
        elif app.applied.get("low", 0) > 0:
            estado.set_text("protected")
            estado.get_style_context().add_class("ok")
        if estado.get_text():
            top.pack_start(estado, False, False, 0)   # an empty pill is only a ghost block

        uso = Gtk.Label(label=mb(app.pss_kb), xalign=1)
        uso.get_style_context().add_class("uso")
        uso.set_size_request(84, -1)
        top.pack_start(uso, False, False, 0)

        if app.kind == "app" and not app.frozen:
            self._espiar = Gtk.Button()
            self._espiar.set_relief(Gtk.ReliefStyle.NONE)
            self._espiar.get_style_context().add_class("ghost")
            self._espiar.get_style_context().add_class("eye")
            self._espiar.set_tooltip_text(f"Show the window of {app.label}")
            icone = self._eye_icon(theme.rgba(theme.C.text_muted))
            if icone is not None:
                self._espiar.set_image(icone)
            else:
                self._espiar.set_label("›")
            self._espiar.connect("clicked", lambda *_: on_eye(app))
            top.pack_start(self._espiar, False, False, 0)

        rotulo = self._rotulo_acao(app, self._scopeable)
        ja_ajustado = app.controllable and (app.frozen or app.applied.get("high", UNLIMITED) != UNLIMITED
                                            or app.applied.get("low", 0) > 0)
        if ja_ajustado:
            rotulo = "Release" if not app.frozen else "Resume"
        botao = Gtk.Button(label=rotulo)
        botao.set_tooltip_text(self._dica(app, self._scopeable))
        botao.connect("clicked", lambda *_: on_action(app))
        botao.set_sensitive(app.controllable or self._scopeable)
        top.pack_start(botao, False, False, 0)

        self.bar = Gtk.DrawingArea()
        self.bar.set_size_request(-1, 4)
        self.bar.set_hexpand(True)
        self.bar.connect("size-allocate", lambda *_: self.bar.queue_draw())
        self.pack_start(self.bar, False, False, 6)
        self._max_mb = max_mb
        self.bar.connect("draw", self._on_draw_bar)

        meta_txt = []
        if len(app.pids) > 1:
            meta_txt.append(f"{len(app.pids)} processes")
        if app.controllable:
            meta_txt.append("manageable")
        elif self._scopeable:
            meta_txt.append("no memory scope of its own")
        else:
            meta_txt.append("part of the system")
        meta = Gtk.Label(label=" · ".join(meta_txt), xalign=0)
        meta.get_style_context().add_class("appmeta")
        self.pack_start(meta, False, False, 0)

    @staticmethod
    def _ja_separado(app: App) -> bool:
        return any("/stillpoint-" in c for c in app.cgroups)

    @staticmethod
    def _rotulo_acao(app: App, scopeable: bool = False) -> str:
        if not app.controllable and (scopeable or AppRow._ja_separado(app)):
            return "Open protected"
        if app.frozen:
            return "Resume"
        if app.applied.get("high", UNLIMITED) != UNLIMITED:
            return "Release"
        if app.applied.get("low", 0) > 0:
            return "Unprotect"
        return "Ease"

    @staticmethod
    def _dica(app: App, scopeable: bool = False) -> str:
        if not app.controllable and (scopeable or AppRow._ja_separado(app)):
            return ("Opens the app inside a protected memory scope (no root needed). "
                    "Close the app first so the next launch starts out protected.")
        if app.frozen:
            return "Puts the app back to normal"
        if app.applied.get("high", UNLIMITED) != UNLIMITED:
            return "Removes the brake that makes the app give memory back"
        if app.applied.get("low", 0) > 0:
            return "Stops reserving memory for this app"
        return "Brakes this app so the rest of the system breathes (nothing is closed)"

    def _on_draw_bar(self, area, cr) -> bool:
        return self._draw_bar(area, cr, self.app, self._max_mb)

    @staticmethod
    def _draw_bar(area, cr, app: App, max_mb: float) -> bool:
        width = area.get_allocated_width()
        frac = min(1.0, app.mb / max(1.0, max_mb))
        cr.set_source_rgb(*theme.C.surface_raised)
        cr.rectangle(0, 0, width, 4)
        cr.fill()
        cor = theme.C.accent
        if app.frozen:
            cor = theme.C.info
        elif app.applied.get("high", UNLIMITED) != UNLIMITED:
            cor = theme.C.warn
        elif app.applied.get("low", 0) > 0:
            cor = theme.C.accent
        else:
            cor = theme.C.text_dim if app.kind == "sistema" else theme.C.text_muted
        cr.set_source_rgb(*cor)
        w = max(2.0, width * frac)
        r = 2.0
        cr.arc(max(r, w - r), 2, r, -math.pi / 2, math.pi / 2)
        cr.arc(r, 2, r, math.pi / 2, 3 * math.pi / 2)
        cr.close_path()
        cr.fill()
        return False


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, rules: Rules | None = None) -> None:
        super().__init__(application=app, title="Stillpoint")
        self.set_default_size(640, 600)
        self.set_size_request(480, 400)
        self.manager = Manager()
        self.regras = Regras()
        self.diretor = Director(self.manager, self.regras)
        self.auto = False
        self.cache = ProcCache()
        self.bandeja = None
        self.last: Snapshot | None = None
        self._toasts: list[Gtk.Widget] = []
        # the app picture in the taskbar: uses the installed icon package and, if it is not
        # there (running from source), the file that sits next to the code
        self.set_icon_name("stillpoint")
        for cand in (os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "packaging", "stillpoint.png"),
                     "/usr/share/icons/hicolor/256x256/apps/stillpoint.png"):
            if cand and os.path.exists(cand):
                try:
                    self.set_icon_from_file(cand)
                    break
                except Exception:
                    pass
        self.set_position(Gtk.WindowPosition.CENTER)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.get_style_context().add_class("root")
        self.add(root)

        root.pack_start(self._header(), False, False, 0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(180)
        self.stack.add_titled(self._page_now(), "agora", "Now")
        self.stack.add_titled(self._page_apps(), "apps", "Apps")
        self.stack.add_titled(self._page_sistema(), "sistema", "System")
        root.pack_start(self.stack, True, True, 0)
        root.pack_start(self._footer(), False, False, 0)

        GLib.timeout_add(2500, self.refresh)
        GLib.idle_add(self.refresh)

    # ───────────── header ─────────────
    def _header(self) -> Gtk.Widget:
        hb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        hb.get_style_context().add_class("nav")
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.set_border_width(16)
        marca = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        t = Gtk.Label(label="Stillpoint", xalign=0)
        t.get_style_context().add_class("brand")
        s = Gtk.Label(label="your computer is at ease", xalign=0)
        s.get_style_context().add_class("brand-sub")
        marca.pack_start(t, False, False, 0)
        marca.pack_start(s, False, False, 0)
        top.pack_start(marca, True, True, 0)
        desf = Gtk.Button(label="Undo")
        desf.connect("clicked", lambda *_: self._undo())
        top.pack_start(desf, False, False, 0)
        esconder = Gtk.Button(label="Hide")
        esconder.get_style_context().add_class("ghost")
        esconder.set_tooltip_text("Keeps running in the tray, measuring and warning without getting in the way")
        esconder.connect("clicked", lambda *_: self.hide())
        top.pack_start(esconder, False, False, 0)
        hb.pack_start(top, False, False, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=22)
        tabs.get_style_context().add_class("tabs")
        tabs.set_border_width(0)
        tabs.set_margin_start(16)
        tabs.set_margin_bottom(2)
        self.tab_buttons: list[Gtk.Button] = []
        for key, label in (("agora", "Now"), ("apps", "Apps"), ("sistema", "System")):
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("tab")
            b.connect("clicked", lambda _b, k=key: self._set_tab(k))
            tabs.pack_start(b, False, False, 0)
            self.tab_buttons.append(b)
        self.tab_buttons[0].get_style_context().add_class("active")
        hb.pack_start(tabs, False, False, 0)
        return hb

    def _set_tab(self, key: str) -> None:
        self.stack.set_visible_child_name(key)
        if key == "sistema" and getattr(self, "last", None) is not None:
            self._fill_sistema(self.last)   # opens with the numbers already, no wait for the next cycle
        for b, k in zip(self.tab_buttons, ("agora", "apps", "sistema")):
            ctx = b.get_style_context()
            if k == key:
                ctx.add_class("active")
            else:
                ctx.remove_class("active")

    # ───────────── "Now" page ─────────────
    def _page_now(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_border_width(20)
        self.gauge = Gauge()
        box.pack_start(self.gauge, False, False, 0)
        self.spark = Spark()
        box.pack_start(self.spark, False, False, 0)
        self.veredito = Gtk.Label(xalign=0, wrap=True)
        self.veredito.get_style_context().add_class("h2")
        box.pack_start(self.veredito, False, False, 0)
        self.explicacao = Gtk.Label(xalign=0, wrap=True)
        self.explicacao.get_style_context().add_class("body")
        self.explicacao.set_line_wrap_mode(2)
        box.pack_start(self.explicacao, False, False, 0)
        self.estado_linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.pilula = Gtk.Label(label="")
        self.pilula.get_style_context().add_class("pill")
        self.estado_txt = Gtk.Label(label="", xalign=0)
        self.estado_txt.get_style_context().add_class("small")
        self.estado_linha.pack_start(self.pilula, False, False, 0)
        self.estado_linha.pack_start(self.estado_txt, True, True, 0)
        box.pack_start(self.estado_linha, False, False, 0)
        self.feitos_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self.feitos_box, False, False, 0)
        self.toasts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.pack_start(self.toasts_box, False, False, 0)
        self.acao_principal = Gtk.Button(label="Ease memory now")
        self.acao_principal.get_style_context().add_class("primary")
        self.acao_principal.connect("clicked", lambda *_: self.aliviar_maior())
        linha_acoes = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        linha_acoes.pack_start(self.acao_principal, False, False, 0)
        self.sw_auto = Gtk.Switch()
        self.sw_auto.set_valign(Gtk.Align.CENTER)
        self.sw_auto.connect("notify::active", self._alternar_auto)
        # clicking the text also toggles it (the switch alone is small to aim at)
        self.lbl_auto = Gtk.Button(label="Look after it automatically")
        self.lbl_auto.get_style_context().add_class("ghost")
        self.lbl_auto.set_relief(Gtk.ReliefStyle.NONE)
        self.lbl_auto.set_valign(Gtk.Align.CENTER)
        self.lbl_auto.connect("clicked", lambda *_: self.sw_auto.set_active(not self.sw_auto.get_active()))
        linha_acoes.pack_start(self.sw_auto, False, False, 0)
        linha_acoes.pack_start(self.lbl_auto, False, False, 0)
        box.pack_start(linha_acoes, False, False, 0)
        return box

    # ───────────── "Apps" page ─────────────
    def _page_apps(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_border_width(20)
        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        filtro = Gtk.Entry()
        filtro.set_placeholder_text("Search for a program")
        filtro.connect("changed", lambda *_: self._fill_apps(self.last))
        hb.pack_start(filtro, True, True, 0)
        self.filtro = filtro
        outer.pack_start(hb, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.apps_box.set_margin_top(4)
        self.apps_children: list[AppRow] = []
        sw.add(self.apps_box)
        outer.pack_start(sw, True, True, 0)
        return outer

    # ───────────── "System" page ─────────────
    def _page_sistema(self) -> Gtk.Widget:
        sw = Gtk.ScrolledWindow()                  # on a short screen, scroll instead of cutting off
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(20)
        sw.add(box)
        self.sistema_box = box
        return sw

    def _fill_sistema(self, s: Snapshot) -> None:
        for ch in self.sistema_box.get_children():
            ch.destroy()
        self._card(box=self.sistema_box, titulo="Memory",
                   linhas=[("Free right now", gb(s.mem.available_kb)),
                           ("In use", gb(s.mem.used_kb)),
                           ("Total", gb(s.mem.total_kb))])
        self._card(box=self.sistema_box, titulo="Memory swap",
                   linhas=[("Swap in use", f"{gb(s.mem.swap_used_kb)} of {gb(s.mem.swap_total_kb)}"),
                           ("zram (compressed)", gb(s.mem.zram_used_kb)),
                           ("swappiness", str(s.swappiness))],
                   nota="Linux also uses swap for what is not in use right now — it is not 'lost memory'.")
        self._card(box=self.sistema_box, titulo="Disk (often the real cause of the lag)",
                   linhas=[("Disk stalls (1 min)", f"{s.io_psi.full_avg60:.1f} %"),
                           ("Cpu waiting (1 min)", f"{s.cpu_psi.some_avg60:.1f} %")],
                   nota="If disk stalls are high and memory stalls low, the lag is the disk, not RAM.")

    def _card(self, box: Gtk.Box, titulo: str, linhas: list[tuple[str, str]], nota: str = "") -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.set_border_width(14)
        card.get_style_context().add_class("card")
        t = Gtk.Label(label=titulo, xalign=0)
        t.get_style_context().add_class("label")
        card.pack_start(t, False, False, 0)
        grid = Gtk.Grid(column_spacing=18, row_spacing=4)
        for i, (k, v) in enumerate(linhas):
            kl = Gtk.Label(label=k, xalign=0)
            kl.get_style_context().add_class("body")
            vl = Gtk.Label(label=v, xalign=1)
            vl.get_style_context().add_class("num")
            vl.set_hexpand(True)
            grid.attach(kl, 0, i, 1, 1)
            grid.attach(vl, 1, i, 1, 1)
        card.pack_start(grid, False, False, 0)
        if nota:
            n = Gtk.Label(label=nota, xalign=0, wrap=True)
            n.set_line_wrap_mode(2)                # long text wraps at the word, not at a character
            n.get_style_context().add_class("small")
            card.pack_start(n, False, False, 0)
        box.pack_start(card, False, False, 0)
        card.show_all()                    # new cards appear without needing show_all on the window

    # ───────────── footer ─────────────
    def _footer(self) -> Gtk.Widget:
        fb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        fb.set_border_width(12)
        fb.set_margin_start(8)
        self.status = Gtk.Label(label="", xalign=0)
        self.status.get_style_context().add_class("small")
        fb.pack_start(self.status, True, True, 0)
        self.custo = Gtk.Label(label="", xalign=1)
        self.custo.get_style_context().add_class("mono")
        fb.pack_start(self.custo, False, False, 0)
        return fb

    # ───────────── data ─────────────
    def refresh(self) -> bool:
        """One measuring cycle. Never dies: a bad reading is reported, not hidden.

        A timer that raises is silently dropped by GTK, and the window then keeps showing
        the last numbers forever — it looks like "the app stopped measuring". So the cycle
        runs inside a guard, and if something fails the window says so on screen and keeps
        the timer alive.
        """
        try:
            return self._refresh()
        except Exception as e:  # noqa: BLE001 - whatever the collector found, keep the app alive
            self._falhas = getattr(self, "_falhas", 0) + 1
            print(f"[stillpoint] measuring cycle failed ({type(e).__name__}: {e})", flush=True)
            self.status.set_text("Could not measure — retrying in a few seconds")
            # fail soft, but never pretend: the verdict is the first thing read, so it says
            # right away that the numbers on screen are the old ones (name kept out of the
            # screen: an exception name means nothing to the person reading it).
            self.veredito.set_text("I could not measure right now.")
            self.explicacao.set_text(
                "The numbers on screen are the last ones I could read; they will update as soon as "
                f"the system answers again ({type(e).__name__} on the terminal log).")
            if self.bandeja is not None:
                try:
                    self.bandeja.atualizar("atencao", "stillpoint: could not measure")
                except Exception:
                    pass
            return True

    def _refresh(self) -> bool:
        self._falhas = 0
        s = snapshot(self.cache)
        self.last = s
        self.gauge.update(s)
        self.spark.push(max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6))
        self._veredito(s)
        if self.auto:
            novas = self.diretor.step(s, janelas_ativas())
            for d in novas:
                self.toast(f"{d.app}: {d.motivo}", "accent" if d.action != "frear" else "warn")
        self._estado(s)
        self._feitos()
        if self.bandeja is not None:
            p = max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6)
            self.bandeja.atualizar("travando" if p >= 35 else "atencao" if p >= 12 else "calmo",
                                   f"memory {p:.0f}% stalling, {gb(s.mem.available_kb)} available")
        self._fill_apps(s)
        if self.stack.get_visible_child_name() == "sistema" or not getattr(self, "_sistema_ok", False):
            # first build already done: switching tabs does not show an empty screen
            self._fill_sistema(s)
            self._sistema_ok = True
        self.status.set_text(f"Updated at {GLib.DateTime.new_now_local().format('%H:%M:%S')}, "
                             f"{s.scan_ms:.0f} ms per measuring cycle")
        self.custo.set_text(f"Stillpoint itself uses {self._self_rss():.0f} MB")  # honest: it is what shows in the monitor
        return True

    def _self_rss(self) -> float:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
        return 0.0

    def _veredito(self, s: Snapshot) -> None:
        p = max(s.mem_psi.full_avg10, s.mem_psi.some_avg10 * 0.6)
        io = s.io_psi.full_avg10
        if self.auto:
            from .director import frase
            foco_app = next((a for a in s.apps if a.key == self.diretor.st.foco_key), None)
            self.veredito.set_text(frase(s, foco_app.label if foco_app else None))
            self.explicacao.set_text(
                "Automatic mode on: it protects the app in front, brakes what is weighing behind "
                "and gives everything back when the squeeze passes. Each action shows up below.")
            return
        if p < 5:
            if io > 10:
                self.veredito.set_text("Memory is calm — the delay comes from the disk.")
                self.explicacao.set_text(
                    f"Disk stalls at {io:.0f}% (1 min). That is the hard drive answering slowly, not a lack of RAM. "
                    "Stillpoint shows both so memory is not blamed by mistake.")
            else:
                self.veredito.set_text("Everything at ease.")
                self.explicacao.set_text("No app is squeezing memory right now. Carry on.")
        elif p < 35:
            self.veredito.set_text("Memory is getting tight.")
            self.explicacao.set_text(
                "Some programs are waiting for memory. Ease brakes the app that grew most — "
                "nothing is closed — and it can be undone.")
        else:
            maior = max((a for a in s.apps if a.kind == "app" and a.mb >= 100), key=lambda a: a.mb, default=None)
            self.veredito.set_text("The system is stalling for lack of memory.")
            if maior:
                self.explicacao.set_text(
                    f"The heaviest is {maior.label} ({maior.mb:.0f} MB). Ease gives that memory back "
                    "without closing it.")
            else:
                self.explicacao.set_text("Ease gives memory back from the biggest apps without closing any.")

    def _estado(self, s: Snapshot) -> None:
        ctx = self.pilula.get_style_context()
        for c in ("ok", "warn", "danger"):
            ctx.remove_class(c)
        foco = next((a for a in s.apps if a.key == self.diretor.st.foco_key), None)
        if self.auto:
            self.pilula.set_text("automatic")
            ctx.add_class("ok")
            self.estado_txt.set_text(f"Protecting {foco.label}" if foco else "Watching windows and memory")
        else:
            self.pilula.set_text("you are in control")
            self.estado_txt.set_text("Turn on automatic below if you want it to look after the machine")

    def _feitos(self) -> None:
        for ch in self.feitos_box.get_children():
            ch.destroy()
        itens = decisoes_recentes(self.diretor)
        if not itens:
            return
        titulo = Gtk.Label(label="What it did", xalign=0)
        titulo.get_style_context().add_class("small")
        self.feitos_box.pack_start(titulo, False, False, 0)
        for texto, tipo in itens:
            l = Gtk.Label(label=texto, xalign=0)
            l.get_style_context().add_class("body")
            l.set_ellipsize(3)
            self.feitos_box.pack_start(l, False, False, 0)
        self.feitos_box.show_all()

    def espiar(self, a: App) -> None:
        """Asks the window manager to show the app (nothing is squeezed)."""
        try:
            from gi.repository import Gdk, Wnck
            screen = Wnck.Screen.get_default()
            screen.force_update()
            for w in screen.get_windows():
                if w.get_pid() in a.pids:
                    w.activate(Gtk.get_current_event_time() if Gtk.get_current_event_time() else 0)
                    return
        except Exception:
            pass
        self.toast(f"No open window of {a.label} was found.", "warn")

    def _alternar_auto(self, sw, _gparam=None) -> None:
        self.auto = sw.get_active()
        if self.auto:
            # honest warning: what it is going to do, in plain words
            self.toast("Automatic on. It protects the app in front, brakes what is weighing behind "
                       "and releases on its own. Everything is given back on exit.", "accent")
        else:
            self.diretor.encerrar()
        self._assinatura = None
        self.refresh()

    def _fill_apps(self, s: Snapshot | None) -> None:
        if s is None:
            return
        texto = self.filtro.get_text().strip().lower()
        apps = [a for a in s.apps if a.kind in ("app", "terminal", "sistema") and a.pss_kb > 20 * 1024]
        # manageable first; within each group, biggest first
        apps.sort(key=lambda a: (not a.controllable, a.kind != "app", -a.pss_kb))
        if texto:
            apps = [a for a in apps if texto in a.label.lower()]
        apps = apps[:40]
        max_mb = max((a.mb for a in apps), default=1)
        assinatura = [(a.key, round(a.pss_kb / 4096), a.frozen, a.applied.get("high", UNLIMITED) != UNLIMITED,
                       a.applied.get("low", 0) > 0) for a in apps]
        if getattr(self, "_assinatura", None) == assinatura and not texto:
            return
        self._assinatura = assinatura
        for ch in self.apps_box.get_children():
            ch.destroy()
        for a in apps:
            row = AppRow(a, self.agir, max_mb, self.espiar)
            self.apps_box.pack_start(row, False, False, 0)
        self.apps_box.show_all()

    # ───────────── actions ─────────────
    def agir(self, a: App) -> None:
        st = a.applied
        # release = undo everything for the app at once (brake, protection, pause)
        if a.controllable and (a.frozen or st.get("high", UNLIMITED) != UNLIMITED or st.get("low", 0) > 0):
            r = self.manager.reset(a)
            self.toast(f"{a.label} is back to normal." if r.ok else "Did not work: " + r.message,
                       "accent" if r.ok else "warn")
            self._assinatura = None
            self.refresh()
            return
        if not a.controllable:
            r = self.manager.open_app(a)
            self.toast(("done: " if r.ok else "did not work: ") + r.message, "accent" if r.ok else "warn")
            self._assinatura = None
            return
        if is_never_touch(a) and not is_signal(a):
            self.toast(f"{a.label} is essential for the computer to work — it is never squeezed. "
                       "Braking that is the shortest way to lose keyboard, sound or the session.", "warn")
            return
        if a.frozen:
            r = self.manager.resume(a)
        elif st.get("high", UNLIMITED) != UNLIMITED:
            r = self.manager.unbrake(a)
        elif st.get("low", 0) > 0:
            r = self.manager.unprotect(a)
        else:
            # an app with a live session gets the guide as its ceiling: only the excess is squeezed
            teto = max(int(a.mb * 0.65), self.diretor.r.guidão_mb) if is_signal(a) else None
            if teto is not None and teto >= a.mb:
                self.toast(f"{a.label} is already at its safe size — squeezing more would break it.", "warn")
                return
            r = self.manager.brake(a, high_mb=teto)
        self.toast(("done: " if r.ok else "did not work: ") + r.message, "accent" if r.ok else "warn")
        self._assinatura = None
        self.refresh()

    def aliviar_maior(self) -> None:
        s = self.last
        if not s:
            return
        cands = [a for a in s.apps if a.controllable and a.kind == "app" and a.mb >= 80
                 and a.applied.get("high", UNLIMITED) == UNLIMITED and not a.frozen
                 and not (is_never_touch(a) and not is_signal(a))]
        if not cands:
            sem = [a for a in s.apps if a.mb >= 200 and self.manager.scopeable(a)]
            if sem:
                maior = max(sem, key=lambda a: a.mb)
                r = self.manager.open_app(maior)
                self.toast(("done: " if r.ok else "did not work: ") + r.message, "accent" if r.ok else "warn")
            else:
                self.toast("No app big enough to ease right now.", "warn")
            return
        maior = max(cands, key=lambda a: a.mb)
        r = self.manager.brake(maior, high_mb=max(int(maior.mb * 0.65), self.diretor.r.guidão_mb)
                                if is_signal(maior) else None)
        self.toast((f"Brake applied to {maior.label} ({maior.mb:.0f} MB) — nothing was closed."
                    if r.ok else "Could not: " + r.message), "accent" if r.ok else "warn")
        self._assinatura = None
        self.refresh()

    def _undo(self) -> None:
        r = self.manager.undo_last()
        self.toast(r.message, "accent" if r.ok else "warn")
        self._assinatura = None
        self.refresh()

    def toast(self, texto: str, kind: str = "accent") -> None:
        t = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        t.get_style_context().add_class("toast")
        t.get_style_context().add_class("toast-" + kind)
        l = Gtk.Label(label=texto, xalign=0, wrap=True)
        l.get_style_context().add_class("body")
        t.pack_start(l, True, True, 0)
        self.toasts_box.pack_start(t, False, False, 0)
        self.toasts_box.show_all()
        self._toasts.append(t)
        if len(self._toasts) > 3:
            self._toasts.pop(0).destroy()

        def remover():
            if t.get_parent() is not None:
                t.destroy()
            if t in self._toasts:
                self._toasts.remove(t)
            return False

        GLib.timeout_add_seconds(14, remover)
