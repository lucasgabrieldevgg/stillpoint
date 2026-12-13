"""Measure whether the automation helps or hurts, and stop it when it hurts.

The honest metric is not "free memory" (that always looks better) nor "pressure went down
because an app was squeezed" (that is cause, not benefit). Márcia's question was about the
disconnect, so this module answers exactly that:

  stalls   how many times the whole session froze for longer than a second (only possible
           with the long PSI average, 1 % of 5 min ≈ 3 s of stall)
  lag      the user's own word for "the app stopped answering": it happens when the kernel
           waits on the disk, not only on memory. So the same 1 s+ freeze is also counted
           from the disk-pressure average.

`Guide.ciclo()` keeps a 10-minute window of those samples and the automation asks it before
braking. If the stalls got twice as common while apps were being squeezed, the brake is
released and not re-applied for 10 minutes: squeezing a live session pushed it into swap,
which made the machine wait on that same slow disk. That is exactly the failure this module
exists to prevent, measured instead of argued.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

FREIO_JANELA = 1.0          # a real stall: the session stopped for more than 1 s
FREIO_AVISO = 2.0           # extra stalls per 10 min (same pace) already count as a worsening
BOOT_MINIMO_S = 120         # less than 2 min of baseline after login decides nothing
GRAVE_S = 5.0               # above this, the suggestion becomes stop (freeze) instead of brake


@dataclass
class Contagem:
    travadas: int = 0        # how many stalls of ≥ 1 s since the last reading
    pior_s: float = 0.0      # how long the longest of them lasted
    lag_dispo: int = 0      # stalls with the disk tight at the same moment


class Guide:
    """Ratio of stalls before and after touching the apps' memory."""

    BASELINE_MIN = BOOT_MINIMO_S      # baseline seconds required before judging

    def __init__(self) -> None:
        self.hist: list[tuple[float, Contagem]] = []
        self._ultimo: tuple[float, float, float] | None = None       # (t, stall_s, lag_s)
        self.pausado_ate: float = 0.0

    def ciclo(self, snap, agora: float | None = None) -> Contagem:
        """Records what happened since the previous cycle (deltas of the kernel counters)."""
        agora = time.time() if agora is None else agora
        stall = snap.mem_psi.full_total_us / 1e6
        lag = snap.io_psi.full_total_us / 1e6
        t0, s0, l0 = self._ultimo if self._ultimo else (0.0, stall, lag)
        if agora > t0:
            # how many seconds of stalling and of disk wait since the last cycle
            travadas = int((stall - s0) // FREIO_JANELA)
            c = Contagem(travadas=travadas, pior_s=max(0.0, stall - s0),
                         lag_dispo=int((lag - l0) >= FREIO_JANELA) if travadas else 0)
        else:
            c = Contagem()
        self._ultimo = (agora, stall, lag)
        self.hist.append((agora, c))
        self.hist = [(t, v) for t, v in self.hist if agora - t <= 600]
        return c

    @property
    def inicio(self) -> float:
        """When the stored measurements began (use after changing `hist`)."""
        return self.hist[0][0] if self.hist else time.time()

    def travadas(self, desde: float, ate: float | None = None) -> int:
        """Stalls counted from `desde` (and, optionally, only up to `ate`)."""
        return sum(c.travadas for t, c in self.hist if t >= desde and (ate is None or t <= ate))

    def sugestao(self, cancelar: bool) -> str:
        """'brake' | 'stop' | 'nothing' | 'no data' — the hint the window shows."""
        if not cancelar:
            return "nothing"
        total = self.travadas(time.time() - 600)
        if not self.hist or total == 0:
            return "brake" if len(self.hist) >= 6 else "no data"
        return "stop"

    def pausar(self) -> None:
        """Did the brake make the PC stall more? Stops the automation for 10 min (the director gives it back)."""
        self.pausado_ate = time.time() + 600

    @property
    def pausado(self) -> bool:
        return time.time() < self.pausado_ate
