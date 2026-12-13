# Stillpoint

**A memory pressure manager that actually manages.** When memory runs short, most tools
show a coloured bar and stop there. Stillpoint measures how close the machine is to choking
and then takes small, reversible steps so it does not: it protects the app you are using,
brakes a heavy app you left in the background, and can pause one you forgot about. Nothing
is killed, and every change can be undone.

The name: from archery and sailing, the moment of stillness where aim and motion meet —
what a machine feels like when nothing is squeezing it.

Essential by default: the audio and input servers, the panel, the session, your terminal and
any app carrying a live session (a conversation, a call, an open document) are never braked
or frozen — by the automation or by a click. If the brake ever makes the machine stall more
than before, Stillpoint releases it and stops itself for ten minutes.

![Stillpoint on Linux](docs/screenshot-linux.svg)

## Download

**Latest release: v0.1.2** — ready-to-use installers, no Python needed:

**Windows** — download and run the `.exe`:

https://github.com/lucasgabrieldevgg/stillpoint/releases/download/v0.1.2/Stillpoint-v0.1.2-windows-x64.exe

**Linux** — download the tarball, extract and install (no root, installs to `~/.local`):

https://github.com/lucasgabrieldevgg/stillpoint/releases/download/v0.1.2/stillpoint-v0.1.2-linux.tar.gz

```bash
tar -xzf stillpoint-v0.1.2-linux.tar.gz && cd stillpoint-*-linux
./packaging/install.sh
stillpoint
```

All releases:

https://github.com/lucasgabrieldevgg/stillpoint/releases

Honest warning: the Windows `.exe` has not been tested on a real Windows machine yet,
and because it is not digitally signed, SmartScreen may warn about an unknown publisher
on first run. Read [WINDOWS.md](WINDOWS.md) for exactly what works and what is estimated.

Prefer running from source? Download, unzip, install:

https://github.com/lucasgabrieldevgg/stillpoint/archive/refs/heads/main.zip

```bash
unzip stillpoint-main.zip && cd stillpoint-main
./packaging/install.sh
stillpoint
```

Windows from source (PySide6 port):

```bat
pip install --user PySide6
python -m stillpoint.win.app_win
```

To build a single-file `Stillpoint.exe` yourself (on Windows):
`pyinstaller --noconsole --onefile --name Stillpoint stillpoint/win/app_win.py`.

## What it really changes

On Linux the kernel already exposes everything needed to divide memory between apps:
control groups (cgroup v2). Stillpoint uses them with the permissions the user already has —
no root, no new packages.

| Action | What it does | Mechanism |
| --- | --- | --- |
| Protect | The focused app is served before the rest; it is not the one evicted or swapped out first | `memory.low` + `memory.swap.high` on the app's cgroup |
| Brake | A heavy background app returns memory to the system without being closed | `memory.high` (a soft ceiling: the app keeps running, slower) |
| Pause | An app you have not touched for a while stops using CPU and memory but keeps its state | `cgroup.freeze` |
| Open protected | An app with no scope of its own is started inside one, already protected | `systemd-run --user --scope -p MemoryLow=…` |
| Undo | Restores the exact value each file had before Stillpoint touched it | a stack of previous values, also applied on exit |

Measurements on the target machine (Intel Celeron 3205U, 3.7 GiB of RAM, HDD):

- Under real pressure, braking a 700 MB test app released ≈ 300 MB to the rest of the
  system: its memory went from 700 MB to 401 MB, free memory from 1361 MB to 1598 MB,
  and nothing was killed or closed.
- The automation reduced memory pressure from **67.2 % to 36.1 %** over the same workload.
- Stillpoint itself costs about **60 MB** and 200 ms per measuring cycle.

The gauge is not "free RAM" (a number that lies on Linux). It is **memory pressure** (PSI):
the percentage of time the system was actually stalled waiting for memory in the last 10
seconds. Under 5 % feels smooth; above 35 % you feel the lag.

## Install (Linux)

Requires Python 3, GTK 3 and Cairo — packages the desktop already ships on Linux Mint,
Ubuntu, Debian, Fedora and Arch (`python3-gi`, `python3-cairo`).

```bash
git clone https://github.com/lucasgabrieldevgg/stillpoint.git && cd stillpoint
./packaging/install.sh              # installs to ~/.local, adds a menu entry
./packaging/install.sh --autostart  # also opens with the session
stillpoint                          # run it
./packaging/install.sh --uninstall  # remove what it installed
```

Prefer no install? `./packaging/stillpoint` runs straight from the checkout.

Closing the window leaves Stillpoint in the tray (StatusNotifierItem — XFCE, KDE, GNOME and
LXQt panels all host it). Left click opens the window; right click has the four things that
matter: open, look after it automatically, release everything, quit.

## Windows

There is a port in `stillpoint/win/` (PySide6, Win32 through `ctypes`, system tray icon, open
at login). Windows has no equivalent of `memory.low`/`memory.high`, so that port is honest
about its limits: it brakes with priority and EcoQoS, frees memory with working-set
trimming, and its pressure reading is an **estimate**. Read [WINDOWS.md](WINDOWS.md) before
judging it — it lists exactly what works and what still needs a real Windows machine.

```bat
pip install --user PySide6
python -m stillpoint.win.app_win            :: run from source
pyinstaller --noconsole --onefile --name Stillpoint stillpoint/win/app_win.py
```

## How it decides

"Look after it automatically" follows three rules, each of them reversible and logged in the
"What it did" list:

1. **Focus is protected.** The app whose window you are using gets `memory.low`; the rest of
   the system only claims that memory if nothing else needs it.
2. **Heavy and idle gets braked.** When pressure passes 20 % and an app above 350 MB has not
   been focused for a while, it gets a ceiling of at least 1536 MB (~65 % of its current
   size, or that floor if the app is smaller). The brake is released as soon as pressure
   falls under 8 %, when you focus that app, or when you press Undo; it also expires on its
   own.
3. **Pause is opt-in.** Freezing an app is the most aggressive move, so it is off by default
   and only covers apps with no window and no recent activity.

**Essentials are never touched.** The audio and input servers, the panel and its launcher,
the clipboard, the session, D-Bus, keyring, Stillpoint itself, any terminal, and any app
carrying a live session (deepai-code, Claude, Zoom, Teams, Discord, Slack, Obs, a blender
render, ffmpeg, VS Code) are refused by both the automation and a manual click, with a
sentence saying why. "Essential" here means *Stillpoint never squeezes it*: the kernel can
still reclaim their cold memory, which is what `memory.low` on the app in front prevents.

**It corrects itself.** Every brake remembers how much the machine was stalling in the
10 minutes before and after it. If the stall got worse, the brake is released and the
automatic mode stops for a while instead of insisting — on this laptop the real cause was
the hard drive answering a command for 31 s, and blaming memory would have made it worse.

## Why not just "free memory"?

Because on Linux "freeing memory" is mostly theatre: the kernel already reclaims page cache
when it needs to, and dropping it makes the next launch slower. The pages that hurt are
anonymous pages of real apps, and the only honest way to get those back is to give the app
a ceiling (brake), move the app's cold memory to swap (`memory.swap.high`), or stop the app
(pause) — which is what Stillpoint does.

Two things it deliberately does **not** do: run `drop_caches`, and touch settings that need
root (swappiness, zram tuning, disk readahead). Those change the whole machine and deserve
their own confirmation dialog, backups and undo — a next step, not a hidden default.

## Layout

```
stillpoint/          Linux app (GTK 3): collector, manager, director, ui, tray, theme
stillpoint/win/      Windows port (PySide6): same four layers, Win32 through ctypes
packaging/          launcher, .desktop files, user installer, icon
tests/              safety rules (essentials, guide) + Windows port (simulated Win32)
docs/               screenshots, and how the reference pack (ATLAS) was used to build this
WINDOWS.md          honest Windows status
AGENTS.md           the rules this codebase is written by
```

## Licence

MIT. Fonts: Inter and Silkscreen, both SIL Open Font License, licences in `data/fonts/`.
