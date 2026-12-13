"""Is this Windows? Every Windows module asks here before touching a Win32 API.

WHY a dedicated module: the port has to import cleanly on the developer's Linux
box (tests, lint, `python -m py_compile`) while failing fast and explainably if
someone runs it there. Keeping the check in one place means the entry point,
the UI and the tray all give the same message.
"""
from __future__ import annotations

import sys

PORT_MESSAGE = (
    "Stillpoint's Windows port runs on Windows only: this is {os_name}, so no Win32 "
    "API is available here. On Linux use the main app (`python -m stillpoint.app`)."
)


def is_windows() -> bool:
    return sys.platform.startswith("win")


def os_name(platform: str | None = None) -> str:
    """Human-readable name for the message; injectable so tests are OS-agnostic."""
    p = sys.platform if platform is None else platform
    return {"linux": "Linux", "darwin": "macOS"}.get(p, p)


def port_message(platform: str | None = None) -> str:
    return PORT_MESSAGE.format(os_name=os_name(platform))
