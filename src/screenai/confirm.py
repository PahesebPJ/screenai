"""User confirmation backends for actions whose policy is `ask`.

Every backend is fail-closed: only an explicit approval returns True; timeouts, crashes and unexpected
output all mean "no". Backends report `None` from `ask()` when they are *unavailable* so the chain can
fall through to the next one; a definite answer (including a denial or timeout) ends the chain.
"""
from __future__ import annotations

import html
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from .config import Config
from .tools.base import Confirmer

log = logging.getLogger(__name__)

MAX_DETAIL = 600
NOTIFY_TIMEOUT_MS = 30_000
NOTIFY_WAIT_S = 35
ZENITY_TIMEOUT_S = 30
ZENITY_WAIT_S = 35
PANEL_TIMEOUT_S = 60
MODES = ("auto", "panel", "notify", "zenity", "terminal")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def run_command(cmd: Sequence[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    """Default runner: argv list, captured text output, never a shell. Raises on timeout / missing binary."""
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL)


def _truncate(text: str, limit: int = MAX_DETAIL) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class Backend(Protocol):
    def ask(self, title: str, detail: str) -> bool | None:
        """True/False = user answered (or timed out); None = backend unavailable."""
        ...


class PanelConfirmer:
    def __init__(self, request: Callable[..., bool | None] | None = None, *,
                 timeout: float = PANEL_TIMEOUT_S) -> None:
        self._request = request
        self._timeout = timeout

    def _resolve(self) -> Callable[..., bool | None] | None:
        if self._request is not None:
            return self._request
        try:
            from .daemon.ipc import request_confirmation
        except ImportError:
            return None
        return request_confirmation

    def ask(self, title: str, detail: str) -> bool | None:
        request = self._resolve()
        if request is None:
            return None
        try:
            answer = request(title, detail, timeout=self._timeout)
        except Exception as e:  # noqa: BLE001 - an unreachable panel must degrade to the next backend
            log.debug("panel confirmation unavailable: %s", e)
            return None
        return None if answer is None else answer is True

    def confirm(self, title: str, detail: str) -> bool:
        return self.ask(title, detail) is True


class NotifyConfirmer:
    def __init__(self, runner: Runner | None = None) -> None:
        self._run = runner or run_command
        self._has_actions: bool | None = None

    def supports_actions(self) -> bool:
        if self._has_actions is None:
            try:
                done = self._run(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                                  "--object-path", "/org/freedesktop/Notifications", "--method",
                                  "org.freedesktop.Notifications.GetCapabilities"], timeout=3)
                self._has_actions = done.returncode == 0 and "'actions'" in (done.stdout or "")
            except (OSError, subprocess.SubprocessError):
                self._has_actions = False
        return self._has_actions

    def ask(self, title: str, detail: str) -> bool | None:
        if not self.supports_actions():
            return None
        body = html.escape(_truncate(detail), quote=False)
        cmd = ["notify-send", "-a", "ScreenAI", "-u", "critical", "-t", str(NOTIFY_TIMEOUT_MS),
               "-A", "allow=Permitir", "-A", "deny=Cancelar", "--wait", "--", title, body]
        try:
            done = self._run(cmd, timeout=NOTIFY_WAIT_S)
        except FileNotFoundError:
            return None
        except (OSError, subprocess.SubprocessError) as e:
            log.debug("notify confirmation failed: %s", e)
            return False
        return done.returncode == 0 and (done.stdout or "").strip() == "allow"

    def confirm(self, title: str, detail: str) -> bool:
        return self.ask(title, detail) is True


class ZenityConfirmer:
    def __init__(self, runner: Runner | None = None, env: dict[str, str] | None = None) -> None:
        self._run = runner or run_command
        self._env = os.environ if env is None else env

    def ask(self, title: str, detail: str) -> bool | None:
        if not (self._env.get("WAYLAND_DISPLAY") or self._env.get("DISPLAY")):
            return None
        cmd = ["zenity", "--question", f"--title={title}", f"--text={_truncate(detail)}",
               "--ok-label=Permitir", "--cancel-label=Cancelar", f"--timeout={ZENITY_TIMEOUT_S}",
               "--no-markup", "--default-cancel", "--width=420"]
        try:
            done = self._run(cmd, timeout=ZENITY_WAIT_S)
        except FileNotFoundError:
            return None
        except (OSError, subprocess.SubprocessError) as e:
            log.debug("zenity confirmation failed: %s", e)
            return False
        return done.returncode == 0

    def confirm(self, title: str, detail: str) -> bool:
        return self.ask(title, detail) is True


class TerminalConfirmer:
    def __init__(self, prompt: Callable[[str], str] | None = None, *, is_tty: Callable[[], bool] | None = None,
                 stream: Any = None) -> None:
        self._prompt = prompt or input
        self._is_tty = is_tty or (lambda: sys.stdin.isatty() and sys.stdout.isatty())
        self._stream = stream if stream is not None else sys.stderr

    def ask(self, title: str, detail: str) -> bool | None:
        if not self._is_tty():
            return None
        print(f"\n{title}\n{_truncate(detail)}", file=self._stream)
        try:
            answer = self._prompt("¿Permitir? [s/N] ")
        except (EOFError, KeyboardInterrupt, OSError):
            return False
        return answer.strip().casefold() in ("s", "si", "sí", "y", "yes")

    def confirm(self, title: str, detail: str) -> bool:
        return self.ask(title, detail) is True


class ChainConfirmer:
    def __init__(self, backends: Sequence[Backend]) -> None:
        self._backends = list(backends)

    def confirm(self, title: str, detail: str) -> bool:
        for backend in self._backends:
            try:
                answer = backend.ask(title, detail)
            except Exception as e:  # noqa: BLE001 - fail closed on any unexpected backend error
                log.warning("confirmation backend %s crashed: %s", type(backend).__name__, e)
                return False
            if answer is not None:
                return answer is True
        return False


def default_confirmer(config: Config, mode: str = "auto") -> Confirmer:
    panel, notify, zenity, terminal = PanelConfirmer(), NotifyConfirmer(), ZenityConfirmer(), TerminalConfirmer()
    forced: dict[str, Backend] = {"panel": panel, "notify": notify, "zenity": zenity, "terminal": terminal}
    if mode in forced:
        return ChainConfirmer([forced[mode]])
    if mode not in MODES:
        log.warning("unknown confirmation mode %r; using auto", mode)
    chain: list[Backend] = [notify, zenity, terminal]
    if config.get("ui.panel", True):
        chain.insert(0, panel)
    return ChainConfirmer(chain)


__all__ = [
    "ChainConfirmer", "NotifyConfirmer", "PanelConfirmer", "TerminalConfirmer",
    "ZenityConfirmer", "default_confirmer", "run_command",
]
