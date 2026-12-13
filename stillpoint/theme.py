"""Tema do Stillpoint: cores semânticas (tokens) + CSS desenhado à mão.

Paleta: fundo neutro quente-escuro, um acento só (verde-menta = "respira"), e cores de
status reservadas para status. Contrastes verificados (texto ≥ 4,5:1, ícones ≥ 3:1).
Tipografia: Inter (SIL OFL, embutida no pacote) — Silkscreen só em rótulos pequenos.
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_DIR = os.path.dirname(HERE)
FONT_DIR = os.path.join(PKG_DIR, "data", "fonts")


class C:
    bg = (0.075, 0.082, 0.098)          # #131519
    surface = (0.11, 0.12, 0.14)        # #1C1F24
    surface_raised = (0.145, 0.157, 0.18)  # #25282E
    border = (0.22, 0.235, 0.26)
    text = (0.93, 0.94, 0.95)
    text_muted = (0.62, 0.65, 0.69)
    text_dim = (0.46, 0.49, 0.53)
    accent = (0.86, 0.55, 0.06)         # âmbar-sinal #DB8C0F (acento único, instrumento)
    accent_dim = (0.45, 0.42, 0.30)
    warn = (0.98, 0.45, 0.32)           # laranja-coral (pressão)
    danger = (0.96, 0.45, 0.42)         # coral
    info = (0.50, 0.72, 0.98)


def rgba(rgb: tuple[float, float, float], a: float = 1.0) -> str:
    return f"rgba({int(rgb[0] * 255)},{int(rgb[1] * 255)},{int(rgb[2] * 255)},{a:.3f})"


def with_alpha(rgb: tuple[float, float, float], a: float) -> tuple[float, float, float]:
    return (rgb[0] * a, rgb[1] * a, rgb[2] * a)


def pressure_color(v: float) -> tuple[float, float, float]:
    """0–100% de 'trava do sistema' → cor de status."""
    if v < 10:
        return C.accent
    if v < 30:
        return C.accent
    return C.danger


# ícones desenhados em código (sem emoji, sem pacote de ícones): 16×16, traço 1,5 px
SVG_OLHO = """<svg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 16 16'>
<path d='M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z' fill='none'
 stroke='{cor}' stroke-width='1.5' stroke-linejoin='round'/><circle cx='8' cy='8' r='2' fill='{cor}'/></svg>"""

CSS = f"""
@define-color bg {rgba(C.bg)};
@define-color surface {rgba(C.surface)};
@define-color surface2 {rgba(C.surface_raised)};
@define-color border {rgba(C.border)};
@define-color text {rgba(C.text)};
@define-color muted {rgba(C.text_muted)};
@define-color dim {rgba(C.text_dim)};
@define-color accent {rgba(C.accent)};
@define-color warn {rgba(C.warn)};
@define-color danger {rgba(C.danger)};

window, .root {{ background: {rgba(C.bg)}; color: {rgba(C.text)}; }}

/* interruptor: pílula com bolinha. O GTK desenha o knob transbordando e o min-height global
   dos botões esticava a pílula; aqui a altura é fixa e o knob se move pela margem. */
switch {{
  min-width: 46px; min-height: 26px; padding: 0; margin: 0;
  background: {rgba(C.surface_raised)}; border: 1px solid {rgba(C.border)}; border-radius: 999px;
  transition: background 140ms ease-out, border-color 140ms ease-out;
}}
/* o GTK define um tamanho fixo para o interruptor; estas duas linhas deixam a altura do
   knob (e o min-height/max-height da pílula) mandarem no desenho */
switch slider {{ min-width: 20px; min-height: 20px; }}
switch trough {{ border: none; background: transparent; }}
switch:hover {{ border-color: {rgba(C.text_dim)}; }}
switch:checked {{ background: {rgba(C.accent)}; border-color: {rgba(C.accent)}; }}
switch:focus {{ outline: 2px solid {rgba(C.accent)}; outline-offset: 2px; }}
switch slider {{
  min-width: 22px; min-height: 22px; margin: 1px;
  background: {rgba(C.text_dim)}; border: none; border-radius: 999px;
  transition: background 140ms ease-out, margin 140ms ease-out;
}}
switch:checked slider {{ background: #FFFFFF; margin-left: 21px; }}
switch:disabled {{ opacity: 0.45; }}

/* títulos e textos */
.brand {{ font-family: 'Inter'; font-weight: 700; font-size: 15px; letter-spacing: 0.2px; color: {rgba(C.text)}; }}
.brand-sub {{ font-family: 'Inter'; font-size: 11px; color: {rgba(C.text_dim)}; }}
.h1 {{ font-family: 'Inter Display'; font-weight: 700; font-size: 22px; color: {rgba(C.text)}; }}
.h2 {{ font-family: 'Inter'; font-weight: 600; font-size: 15px; color: {rgba(C.text)}; }}
.body {{ font-family: 'Inter'; font-size: 13px; color: {rgba(C.text_muted)}; }}
.small {{ font-family: 'Inter'; font-size: 11px; color: {rgba(C.text_dim)}; }}
.mono {{ font-family: 'Inter'; font-size: 11px; color: {rgba(C.text_dim)}; }}
.uso {{ font-family: 'Inter Display'; font-weight: 600; font-size: 13.5px; color: {rgba(C.text)}; }}
.pill.apppill {{ min-height: 0px; padding: 1px 7px; }}
.approw button:not(.eye) {{ min-height: 26px; padding: 2px 11px; }}
/* o "Aliviar" é a ação principal: um pouco mais alto que os outros botões */
button.primary {{ min-height: 30px; padding-left: 16px; padding-right: 16px; }}
.approw button {{ min-width: 0px; }}
/* sem "pílula de slider" em botões só de ícone */
button.eye {{ min-width: 26px; min-height: 26px; padding: 2px; border-radius: 8px; }}
.label {{ font-family: 'Inter Display'; font-weight: 600; font-size: 11px; color: {rgba(C.text_dim)}; }}
.num {{ font-family: 'Inter Display'; font-weight: 700; font-size: 15px; color: {rgba(C.text)}; }}

/* cartões */
.card {{ background: {rgba(C.surface)}; border-radius: 14px; border: 1px solid {rgba(C.border)}; }}
.card-hi {{ background: {rgba(C.surface)}; border-radius: 14px; border: 1px solid {rgba(C.accent, 0.45)}; }}

/* botões */
button {{
  font-family: 'Inter'; font-weight: 600; font-size: 12.5px;
  background: {rgba(C.surface_raised)}; color: {rgba(C.text)};
  border: 1px solid {rgba(C.border)}; border-radius: 10px;
  padding: 6px 14px; min-height: 30px;
  transition: background 150ms ease-out, border-color 150ms ease-out;
}}
button:hover {{ background: {rgba(C.border)}; border-color: {rgba(C.text_dim)}; }}
button:focus {{ outline: 2px solid {rgba(C.accent)}; outline-offset: 1px; }}
button:disabled {{ color: {rgba(C.text_dim)}; }}
button.primary {{ background: {rgba(C.accent)}; color: #1A1206; border-color: transparent; }}
button.primary:hover {{ background: #EDA23A; }}
button.ghost {{ background: transparent; border-color: transparent; color: {rgba(C.text_muted)}; }}
button.ghost:hover {{ background: {rgba(C.surface_raised)}; color: {rgba(C.text)}; }}
button.danger {{ background: {rgba(C.danger, 0.14)}; color: {rgba(C.danger)}; border-color: {rgba(C.danger, 0.5)}; }}
button.icon {{ min-width: 32px; padding: 6px; }}

/* linha de app */
.approw {{ padding: 10px 12px; border-radius: 12px; }}
.approw:hover {{ background: {rgba(C.surface_raised)}; }}
.appname {{ font-family: 'Inter'; font-weight: 600; font-size: 13.5px; color: {rgba(C.text)}; }}
.appmeta {{ font-family: 'Inter'; font-size: 11px; color: {rgba(C.text_dim)}; }}
.verdict {{ font-family: 'Inter'; font-weight: 600; font-size: 11px; }}
.pill {{
  font-family: 'Inter'; font-weight: 600; font-size: 10.5px;
  border-radius: 999px; padding: 2px 8px; background: {rgba(C.surface_raised)};
  border: 1px solid {rgba(C.border)}; color: {rgba(C.text_muted)};
  min-height: 18px; min-width: 0px;
}}
.pill.ok {{ color: {rgba(C.accent)}; border-color: {rgba(C.accent, 0.45)}; background: {rgba(C.accent, 0.08)}; }}
.pill.warn {{ color: {rgba(C.warn)}; border-color: {rgba(C.warn, 0.45)}; background: {rgba(C.warn, 0.08)}; }}
.pill.danger {{ color: {rgba(C.danger)}; border-color: {rgba(C.danger, 0.45)}; background: {rgba(C.danger, 0.08)}; }}
.pill.frozen {{ color: {rgba(C.info)}; border-color: {rgba(C.info, 0.45)}; background: {rgba(C.info, 0.08)}; }}

/* navegação */
.nav {{ background: {rgba(C.bg)}; border-bottom: 1px solid {rgba(C.border)}; }}
.tab {{
  font-family: 'Inter'; font-weight: 600; font-size: 12.5px; color: {rgba(C.text_dim)};
  background: transparent; border: none; border-bottom: 2px solid transparent;
  border-radius: 0; padding: 10px 2px; min-height: 0;
}}
.tab:hover {{ background: transparent; color: {rgba(C.text)}; }}
.tab.active {{ color: {rgba(C.accent)}; border-bottom-color: {rgba(C.accent)}; box-shadow: none; }}

.tabs button {{ padding-left: 0; padding-right: 0; }}

/* notificações internas */
.toast {{ background: {rgba(C.surface_raised)}; border: 1px solid {rgba(C.border)}; border-radius: 12px; padding: 10px 12px; }}
.toast-accent {{ border-left: 3px solid {rgba(C.accent)}; }}
.toast-warn {{ border-left: 3px solid {rgba(C.warn)}; }}

scrollbar {{ background: transparent; }}
scrollbar slider {{ background: {rgba(C.border)}; border-radius: 6px; min-width: 6px; }}
scrollbar slider:hover {{ background: {rgba(C.text_dim)}; }}

"""


def load_css(screen) -> None:
    """Aplica o CSS na tela (as fontes já foram registradas por install_fonts)."""
    from gi.repository import Gtk
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def _load_fonts_dir(path: str) -> None:
    """Registra um diretório de fontes só para este processo (fontconfig app fonts)."""
    import ctypes
    try:
        fc = ctypes.CDLL("libfontconfig.so.1")
        fc.FcConfigGetCurrent.restype = ctypes.c_void_p
        fc.FcConfigAppFontAddDir.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        fc.FcConfigAppFontAddDir.restype = ctypes.c_int
        cfg = fc.FcConfigGetCurrent()
        fc.FcConfigAppFontAddDir(cfg, os.fsencode(path))
    except OSError:
        pass


_FONTS_LOADED = False


def font_file(names: list[str]) -> str | None:
    for n in names:
        p = os.path.join(FONT_DIR, n)
        if os.path.exists(p):
            return p
    return None


def xft_font_path() -> str:
    """Lista de fontes (caminho completo) para o Xft usar — garante as fontes embutidas
    mesmo em quem não tem Inter instalado. Formato do Xft: caminho:size=...:antialias=true"""
    if not os.path.isdir(FONT_DIR):
        return ""
    partes = []
    for fname in ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf",
                  "Silkscreen-Regular.ttf"):
        p = os.path.join(FONT_DIR, fname)
        if os.path.exists(p):
            partes.append(f"{p}:size=10:antialias=true:hintstyle=hintslight:hinting=true")
    return ",".join(partes)

