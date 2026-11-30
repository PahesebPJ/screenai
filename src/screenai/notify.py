from __future__ import annotations

import shutil
import subprocess


def notify(title: str, body: str, *, urgency: str = "normal", timeout_ms: int = 8000, icon: str = "") -> None:
    """Best-effort desktop notification (no-op when notify-send is missing)."""
    if not shutil.which("notify-send"):
        return
    cmd = ["notify-send", "-a", "ScreenAI", "-u", urgency, "-t", str(timeout_ms)]
    if icon:
        cmd += ["-i", icon]
    cmd += ["--", title, body]
    try:
        subprocess.run(cmd, capture_output=True, timeout=5, check=False)
    except (subprocess.TimeoutExpired, OSError):
        pass
