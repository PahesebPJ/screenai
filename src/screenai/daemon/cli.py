"""CLI for the chat panel: `chat`, `panel`, `status` and `waybar` subcommands."""
from __future__ import annotations

import json
import subprocess
import sys
import time

from . import ipc

START_TIMEOUT = 8.0
PANEL_ACTIONS = ("show", "hide", "toggle", "quit", "ask")


def _err(msg: str) -> int:
    print(f"screenai: {msg}", file=sys.stderr)
    return 1


def start_daemon(config_path: str | None = None, *, hidden: bool = False) -> bool:
    """Launch the panel detached and wait until it answers; False when it never came up."""
    cmd = [sys.executable, "-P", "-m", "screenai.daemon.panel"]
    if hidden:
        cmd.append("--hidden")
    if config_path:
        cmd += ["--config", config_path]
    try:
        proc = subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if ipc.is_running():
            return True
        if proc.poll() is not None:
            return ipc.is_running()
        time.sleep(0.1)
    return False


def cmd_chat(args) -> int:
    if ipc.is_running():
        if args.hidden:
            return 0
        reply = ipc.send({"cmd": "toggle"})
        return 0 if reply and reply.get("ok") else _err("el panel no respondió")
    if not start_daemon(getattr(args, "config", None), hidden=args.hidden):
        return _err("no se pudo iniciar el panel (¿hay una sesión Wayland activa?)")
    return 0


def cmd_panel(args) -> int:
    action = args.action
    message: dict = {"cmd": action}
    if action == "ask":
        text = " ".join(args.text).strip()
        if not text:
            return _err("uso: screenai panel ask <texto> [--screen]")
        message.update(text=text, screen=bool(args.screen))
    if not ipc.is_running():
        if action in ("hide", "quit"):
            print("el panel no está en marcha")
            return 0
        if not start_daemon(getattr(args, "config", None), hidden=action == "ask"):
            return _err("no se pudo iniciar el panel (¿hay una sesión Wayland activa?)")
        if action in ("show", "toggle"):
            return 0
    reply = ipc.send(message)
    if reply is None:
        return _err("el panel no respondió")
    if not reply.get("ok"):
        return _err(str(reply.get("error", "error desconocido")))
    return 0


def cmd_status(args) -> int:
    try:
        from . import waybar

        payload = waybar.status()
    except Exception:  # noqa: BLE001 - Waybar polls this command; it must always print valid JSON
        payload = {"text": "\U000F06A9", "alt": "stopped", "class": "stopped", "tooltip": "ScreenAI"}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_waybar(args) -> int:
    from . import waybar

    if args.action == "snippet":
        print(waybar.snippet(), end="")
        return 0
    try:
        waybar.install(assume_yes=args.yes)
    except waybar.WaybarError as e:
        return _err(str(e))
    return 0


def register(subparsers) -> None:
    chat = subparsers.add_parser("chat", help="abrir/ocultar el panel de chat (lo inicia si no está en marcha)")
    chat.add_argument("--hidden", action="store_true", help="iniciar el panel sin mostrarlo")
    chat.set_defaults(func=cmd_chat)

    panel = subparsers.add_parser("panel", help="controlar el panel: show | hide | toggle | quit | ask")
    panel.add_argument("action", choices=PANEL_ACTIONS)
    panel.add_argument("text", nargs="*", help="texto para 'ask'")
    panel.add_argument("--screen", action="store_true", help="con 'ask': adjuntar una captura")
    panel.set_defaults(func=cmd_panel)

    status = subparsers.add_parser("status", help="estado del panel en JSON para Waybar")
    status.set_defaults(func=cmd_status)

    waybar = subparsers.add_parser("waybar", help="módulo de Waybar: snippet | install")
    waybar.add_argument("action", choices=("snippet", "install"))
    waybar.add_argument("--yes", "-y", action="store_true", help="no pedir confirmación al instalar")
    waybar.set_defaults(func=cmd_waybar)
