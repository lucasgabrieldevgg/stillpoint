# Respiro

**A memory pressure manager that actually manages.** When memory runs short, most tools
show a coloured bar and stop there. Respiro measures how close the machine is to choking
and then takes small, reversible steps so it does not: it protects the app you are using,
brakes a heavy app you left in the background, and can pause one you forgot about. Nothing
is killed, and every change can be undone.

![Respiro on Linux](docs/screenshot-linux.png)

## What it really changes

On Linux the kernel already exposes everything needed to divide memory between apps:
control groups (cgroup v2). Respiro uses them with the permissions the user already has —
no root, no new packages.

| Action | What it does | Mechanism |
| --- | --- | --- |
| Protect | The focused app is served before the rest; it is not the one evicted or swapped out first | `memory.low` + `memory.swap.high` on the app's cgroup |
| Brake | A heavy background app returns memory to the system without being closed | `memory.high` (a soft ceiling: the app keeps running, slower) |
| Pause | An app you have not touched for a while stops using CPU and memory but keeps its state | `cgroup.freeze` |
| Open protected | An app with no scope of its own is started inside one, already protected | `systemd-run --user --scope -p MemoryLow=…` |
| Undo | Restores the exact value each file had before Respiro touched it | a stack of previous values, also applied on exit |

Measurements on the target machine (Intel Celeron 3205U, 3.7 GiB of RAM, HDD):

- Under real pressure, braking a 700 MB test app released ≈ 300 MB to the rest of the
  system: its memory went from 700 MB to 401 MB, free memory from 1361 MB to 1598 MB,
  and nothing was killed or closed.
- The automation reduced memory pressure from **67.2 % to 36.1 %** over the same workload.
- Respiro itself costs about **60 MB** and 200 ms per measuring cycle.

The gauge is not "free RAM" (a number that lies on Linux). It is **memory pressure** (PSI):
the percentage of time the system was actually stalled waiting for memory in the last 10
seconds. Under 5 % feels smooth; above 35 % you feel the lag.

## Install (Linux)

Requires Python 3, GTK 3 and Cairo — packages the desktop already ships on Linux Mint,
Ubuntu, Debian, Fedora and Arch (`python3-gi`, `python3-cairo`).

```bash
git clone https://github.com/lucasgabrieldevgg/respiro.git && cd respiro
./packaging/install.sh              # installs to ~/.local, adds a menu entry
./packaging/install.sh --autostart  # also opens with the session
respiro                             # run it
./packaging/install.sh --uninstall  # remove what it installed
```

Prefer no install? `./packaging/respiro` runs straight from the checkout.

Closing the window leaves Respiro in the tray (StatusNotifierItem — XFCE, KDE, GNOME and
LXQt panels all host it). Left click opens the window; right click has the four things that
matter: open, take care automatically, release everything, quit.

## Windows

There is a port in `respiro/win/` (PySide6, Win32 through `ctypes`, system tray icon, open
at login). Windows has no equivalent of `memory.low`/`memory.high`, so that port is honest
about its limits: it brakes with priority and EcoQoS, frees memory with working-set
trimming, and its pressure reading is an **estimate**. Read [WINDOWS.md](WINDOWS.md) before
judging it — it lists exactly what works and what still needs a real Windows machine.

```bat
pip install --user PySide6
python -m respiro.win.app_win            :: run from source
pyinstaller --noconsole --onefile --name Respiro respiro/win/app_win.py
```

## How it decides

"Take care automatically" follows three rules, each of them reversible and logged in the
"What it did" list:

1. **Focus is protected.** The app whose window you are using gets `memory.low`; the rest of
   the system only claims that memory if nothing else needs it.
2. **Heavy and idle gets braked.** When pressure passes 12 % and an app above 350 MB has not
   been focused for a while, it gets a ceiling at ~70 % of its current size. The brake
   expires on its own after 10 minutes, and is released immediately when pressure falls,
   when you focus that app, or when you press Undo.
3. **Pause is opt-in.** Freezing an app is the most aggressive move, so it is off by default
   and only covers apps with no window and no recent activity.

System infrastructure (the panel, the window manager, the session, D-Bus, keyring, the audio
server, Respiro itself) is on a never-touch list.

## Why not just "free memory"?

Because on Linux "freeing memory" is mostly theatre: the kernel already reclaims page cache
when it needs to, and dropping it makes the next launch slower. The pages that hurt are
anonymous pages of real apps, and the only honest way to get those back is to give the app
a ceiling (brake), move the app's cold memory to swap (`memory.swap.high`), or stop the app
(pause) — which is what Respiro does.

Two things it deliberately does **not** do: run `drop_caches`, and touch settings that need
root (swappiness, zram tuning, disk readahead). Those change the whole machine and deserve
their own confirmation dialog, backups and undo — a next step, not a hidden default.

## Layout

```
respiro/            Linux app (GTK 3): collector, manager, director, ui, tray, theme
respiro/win/        Windows port (PySide6): same four layers, Win32 through ctypes
packaging/          launcher, .desktop files, user installer, icon
tests/              Windows port tests (simulated Win32, run on any OS)
WINDOWS.md          honest Windows status
AGENTS.md           the rules this codebase is written by
```

## Licence

MIT. Fonts: Inter and Silkscreen, both SIL Open Font License, licences in `data/fonts/`.
