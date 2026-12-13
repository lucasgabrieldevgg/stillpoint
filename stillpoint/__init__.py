"""Stillpoint — a memory pressure manager that actually manages.

It measures how close the machine is to choking (PSI on Linux, an estimate on Windows) and
takes small, reversible steps so it does not: protect the app in focus, brake a heavy idle
app, pause one you left behind. Every change is recorded and can be undone.

Linux: cgroup v2 (`memory.low`, `memory.high`, `memory.swap.high`, `cgroup.freeze`), no root.
Windows: process priority, EcoQoS and working-set trimming (`stillpoint.win`).
"""

__version__ = "0.1.0"
