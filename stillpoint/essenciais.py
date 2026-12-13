"""Essentials: the apps and processes Stillpoint must never brake, pause or shrink.

Why this module exists (one shared list for Linux and Windows, so the two ports cannot
drift apart): a memory manager that treats the machine as a pile of equally disposable
apps can cut the very thing that keeps its user connected. That happened once: a long
AI session inside a heavy desktop app got squeezed while the owner was using it.

Three kinds of "essential", in increasing order of trust:

1. PROCESS_KINDS   — infrastructure processes (audio, input, display, keyring, D-Bus…).
2. SHELLS          — the user's terminal (a shell, or a program running inside one).
3. SIGNAL_NAMES    — apps that carry an open conversation, editor session or live call.

Important: being essential does *not* protect an app's memory from being reclaimed by
the kernel. It only means Stillpoint never squeezes it. There is a second, independent
layer for the memory case: `MemAWARE`, the watermark the kernel keeps protecting.
"""
from __future__ import annotations

import re

# ───────────────────────── 1. infrastructure ─────────────────────────
PROCESS_KINDS: frozenset[str] = frozenset({
    # session and display
    "systemd", "systemd-journal", "systemd-logind", "systemd-oomd", "dbus-daemon",
    "dbus-broker", "xorg", "xwayland", "xfwm4", "kwin", "mutter", "gnome-shell",
    "xfdesktop", "xfce4-panel", "plasmashell", "light-locker", "xfce4-screensaver",
    "gnome-shell-calendar-server", "xiccd", "at-spi", "at-spi2-registryd",
    # notifications, settings, session glue
    "xfce4-notifyd", "dunst", "mako", "xfce4-power-manager", "xfsettingsd", "xfconfd",
    "panel-1-whisker", "whisker", "xfce4-whiskermenu", "rofi", "wofi", "dmenu",
    "polkitd", "upowerd", "gnome-keyring-daemon", "kwalletd5", "kwalletd6",
    "evolution-alarm-notify", "mintreport-tray", "xapp-sn-watcher", "wrapper-2.0",
    # sound, network, bluetooth
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "rtkit-daemon",
    "blueman-applet", "blueman-manager", "nm-applet", "NetworkManager",
    # input: this is the one that really hurts if it is squeezed
    "ibus-daemon", "ibus-engine-simple", "ibus-x11", "fcitx", "fcitx5", "sogou-qimpanel",
    # clipboard and file portals
    "clipmenud", "wl-paste", "wl-copy", "xdg-desktop-portal", "xdg-desktop-portal-gtk",
    # the manager itself and its own helpers
    "stillpoint", "restaurar.py", "python3",
})

# ───────────────────────── 2. terminals ─────────────────────────
SHELLS: frozenset[str] = frozenset({
    "bash", "zsh", "sh", "dash", "fish", "ksh", "tcsh", "csh", "nu", "elvish", "xonsh",
    "tmux: server", "tmux", "screen", "ssh", "mosh", "xfce4-terminal", "gnome-terminal",
    "konsole", "alacritty", "kitty", "foot", "wezterm", "tilix", "xterm", "lxterminal",
    "terminator", "urxvt", "rxvt", "st", "ptyxis", "kgx", "guake", "yakuake",
    "powershell.exe", "pwsh.exe", "cmd.exe", "conhost.exe", "windowsterminal.exe",
    "wt.exe", "wsl.exe", "wslhost.exe", "openconsole.exe",
})

# ───────────────────────── 3. signal apps ─────────────────────────
# Matched on the app label / command line. Lowercase, no accents.
SIGNAL_NAMES: frozenset[str] = frozenset({
    # AI assistants and long conversations
    "deepai", "deepseek", "chatgpt", "claude", "gemini", "copilot", "cursor", "windsurf",
    "opencode", "ollama", "lm studio", "lmstudio", "chatbox", "jan", "gpt4all", "perplexity",
    # meetings and live calls
    "zoom", "teams", "meet", "webex", "discord", "slack", "element", "signal",
    "whatsapp", "telegram", "skype", "jitsi", "obs",
    # the app doing the work right now: a render, an export, an encode
    "blender", "kdenlive", "davinci", "shotcut", "ffmpeg", "handbrake", "obs-studio",
    # editors with an open session
    "code", "code - oss", "vscodium", "sublime_text", "pycharm", "idea", "gimp", "inkscape",
})

# Things that look like they are in a terminal but are just a script doing little work.
_TRIVIAL = re.compile(
    r"(grep|rg |sed |awk |head |tail |cat |python3 -c|watch |sleep |ls |echo )"
)


def kind_is_essential(kind: str) -> bool:
    """Infrastructure process: never touched, in any mode."""
    return kind.strip().lower() in PROCESS_KINDS


def is_shell(app) -> bool:
    """A terminal, or a program whose processes are all running inside one.

    `app.comm` is the process name, `app.cmd` the command line (both optional, so the
    simulated Windows collector can stay minimal).
    """
    comm = (getattr(app, "comm", "") or "").strip().lower()
    if comm in SHELLS:
        return True
    cmd = (getattr(app, "cmd", "") or "")
    if cmd and _TRIVIAL.search(cmd):
        return False
    if _TRIVIAL.search(comm):
        return False
    # every process of the app started inside tmux/ssh/screen or a terminal emulator?
    procs = getattr(app, "procs", None) or []
    return bool(procs) and all((getattr(p, "shell", "") or "").strip().lower() in SHELLS for p in procs)


def names(app) -> set[str]:
    """Every name that identifies the app: label, process and parts of the command line."""
    saida = {(getattr(app, "label", "") or "").strip().lower(),
             (getattr(app, "comm", "") or "").strip().lower()}
    cmd = (getattr(app, "cmd", "") or "")
    for parte in cmd.split():
        saida.add(parte.rsplit("/", 1)[-1].lower())
    return {n for n in saida if n}


def runs_inside_terminal(app) -> bool:
    """Opening the app will open a terminal (or it has no window of its own, like nvim/top)."""
    return is_shell(app) or bool(names(app) & SHELLS)


def signal_name(app) -> str:
    """Lowercase haystack for the signal-app list (label + comm + command line)."""
    parts = [getattr(app, "label", "") or "", getattr(app, "comm", "") or "", getattr(app, "cmd", "") or ""]
    return " ".join(parts).lower()


def is_signal(app) -> bool:
    """An app whose state is a live session (a conversation, a call, an open document)."""
    hay = signal_name(app)
    return any(name in hay for name in SIGNAL_NAMES)


def is_never_touch(app) -> bool:
    """Hard block: never brake, pause or reset. Used by the automation and the buttons."""
    comm = (getattr(app, "comm", "") or "").strip().lower()
    return (kind_is_essential(comm) or kind_is_essential(getattr(app, "label", "") or "")
            or comm in SHELLS or is_shell(app))
