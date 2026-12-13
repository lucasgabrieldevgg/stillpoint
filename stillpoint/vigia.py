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

FREIO_JANELA = 1.0          # um travamento de verdade: a sessão parou por mais de 1 s
FREIO_AVISO = 2.0           # travamentos a mais por 10 min (mesmo ritmo) já contam como piora
BOOT_MINIMO_S = 120         # menos de 2 min de linha de base depois do login não decide nada
GRAVE_S = 5.0               # acima disto, a sugestão passa a ser parar (congelar) em vez de frear


@dataclass
class Contagem:
    travadas: int = 0        # quantos travamentos de ≥ 1 s desde a última leitura
    pior_s: float = 0.0      # quanto durou o maior deles
    lag_dispo: int = 0      # travamentos com o disco apertando no mesmo momento


class Guide:
    """Razão entre travamentos antes e depois de mexer na memória dos apps."""

    BASELINE_MIN = BOOT_MINIMO_S      # segundos de linha de base exigidos antes de julgar

    def __init__(self) -> None:
        self.hist: list[tuple[float, Contagem]] = []
        self._ultimo: tuple[float, float, float] | None = None       # (t, stall_s, lag_s)
        self.pausado_ate: float = 0.0

    def ciclo(self, snap, agora: float | None = None) -> Contagem:
        """Registra o que aconteceu desde o ciclo anterior (deltas dos contadores do kernel)."""
        agora = time.time() if agora is None else agora
        stall = snap.mem_psi.full_total_us / 1e6
        lag = snap.io_psi.full_total_us / 1e6
        t0, s0, l0 = self._ultimo if self._ultimo else (0.0, stall, lag)
        if agora > t0:
            # quantos segundos de travamento e de espera no disco desde o último ciclo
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
        """Quando começaram as medidas guardadas (usar depois de mexer em `hist`)."""
        return self.hist[0][0] if self.hist else time.time()

    def travadas(self, desde: float, ate: float | None = None) -> int:
        """Travamentos contados a partir de `desde` (e, opcionalmente, só até `ate`)."""
        return sum(c.travadas for t, c in self.hist if t >= desde and (ate is None or t <= ate))

    def sugestao(self, cancelar: bool) -> str:
        """'frea' | 'pare' | 'nada' | 'sem dados' — a dica que a janela mostra."""
        if not cancelar:
            return "nada"
        total = self.travadas(time.time() - 600)
        if not self.hist or total == 0:
            return "frea" if len(self.hist) >= 6 else "sem dados"
        return "pare"

    def pausar(self) -> None:
        """O freio fez o PC travar mais? Para a automação por 10 min (quem devolve é o condutor)."""
        self.pausado_ate = time.time() + 600

    @property
    def pausado(self) -> bool:
        return time.time() < self.pausado_ate
