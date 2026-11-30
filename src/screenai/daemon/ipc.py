"""Line-delimited JSON IPC over a per-user Unix socket (no GTK imports: used by CLI, confirm and scheduler).

One request object per line, answered by exactly one response line. The server only accepts peers with the
same uid (SO_PEERCRED), caps line length and never evaluates request content.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import socketserver
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_LINE = 64 * 1024
CLIENT_READ_TIMEOUT = 10.0
CONFIRM_MARGIN = 3.0
COMMANDS = frozenset({"ping", "status", "toggle", "show", "hide", "quit", "ask", "reminder", "confirm"})

Handler = Callable[[dict[str, Any]], dict[str, Any]]


class AlreadyRunning(RuntimeError):
    """Another process already answers on the socket."""


def socket_path() -> Path:
    override = os.environ.get("SCREENAI_SOCKET")
    if override:
        return Path(override)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return Path(runtime) / "screenai.sock"
    return Path(f"/tmp/screenai-{os.getuid()}") / "screenai.sock"


def _ensure_parent(path: Path) -> None:
    parent = path.parent
    if os.environ.get("SCREENAI_SOCKET") or not parent.name.startswith("screenai-"):
        parent.mkdir(parents=True, exist_ok=True)
        return
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = parent.stat()
    if st.st_uid != os.getuid():
        raise PermissionError(f"{parent} no pertenece al usuario actual")
    if st.st_mode & 0o077:
        parent.chmod(0o700)


# ── client ───────────────────────────────────────────────────────────────────
def send(message: dict[str, Any], timeout: float = 5) -> dict[str, Any] | None:
    """Send one request; None when the daemon is not running, refuses, times out or answers garbage."""
    deadline = time.monotonic() + timeout
    try:
        payload = json.dumps(message, ensure_ascii=False).encode() + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(max(timeout, 0.01))
            sock.connect(str(socket_path()))
            sock.sendall(payload)
            buf = b""
            while b"\n" not in buf and len(buf) <= MAX_LINE:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                sock.settimeout(remaining)
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        reply = json.loads(buf.split(b"\n", 1)[0])
    except (OSError, ValueError):
        return None
    return reply if isinstance(reply, dict) else None


def is_running() -> bool:
    reply = send({"cmd": "ping"}, timeout=1)
    return bool(reply and reply.get("ok"))


def request_confirmation(title: str, detail: str, timeout: float = 60) -> bool | None:
    """Ask the panel to show Permitir/Cancelar. None when the panel is unavailable."""
    reply = send({"cmd": "confirm", "title": title, "detail": detail, "timeout": timeout},
                 timeout=timeout + CONFIRM_MARGIN)
    if not reply or not reply.get("ok"):
        return None
    return bool(reply.get("approved"))


# ── server ───────────────────────────────────────────────────────────────────
def _peer_uid(sock: socket.socket) -> int:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    dispatch_line: Callable[[bytes], dict[str, Any]]


class _Handler(socketserver.StreamRequestHandler):
    server: _Server

    def handle(self) -> None:
        try:
            if _peer_uid(self.request) != os.getuid():
                log.warning("rejected IPC peer with a different uid")
                return
            self.request.settimeout(CLIENT_READ_TIMEOUT)
            line = self.rfile.readline(MAX_LINE + 1)
            if not line:
                return
            oversized = len(line) > MAX_LINE and not line.endswith(b"\n")
            reply = _error("request too large") if oversized else self.server.dispatch_line(line)
            self.wfile.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            if oversized:
                self._drain()
        except (OSError, ValueError) as e:
            log.debug("IPC connection error: %s", e)


    def _drain(self) -> None:
        self.wfile.flush()
        self.request.shutdown(socket.SHUT_WR)
        drained = 0
        while drained < 8 * MAX_LINE:
            chunk = self.request.recv(65536)
            if not chunk:
                break
            drained += len(chunk)


class IPCServer:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.path = socket_path()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def dispatch_line(self, line: bytes) -> dict[str, Any]:
        try:
            request = json.loads(line)
        except ValueError:
            return _error("invalid JSON")
        if not isinstance(request, dict) or not isinstance(request.get("cmd"), str):
            return _error("expected an object with a string 'cmd'")
        cmd = request["cmd"]
        if cmd == "ping":
            return {"ok": True, "pong": True, "pid": os.getpid()}
        if cmd not in COMMANDS:
            return _error(f"unknown command: {cmd[:40]}")
        try:
            reply = self.handler(request)
        except Exception:
            log.exception("IPC handler failed for %s", cmd)
            return _error("internal error")
        return reply if isinstance(reply, dict) else _error("internal error")

    def start(self) -> None:
        _ensure_parent(self.path)
        if self.path.exists() or self.path.is_symlink():
            if is_running():
                raise AlreadyRunning(str(self.path))
            self.path.unlink(missing_ok=True)
        old_umask = os.umask(0o177)
        try:
            server = _Server(str(self.path), _Handler)
        finally:
            os.umask(old_umask)
        self.path.chmod(0o600)
        server.dispatch_line = self.dispatch_line
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="screenai-ipc", daemon=True,
                                        kwargs={"poll_interval": 0.2})
        self._thread.start()

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        self.path.unlink(missing_ok=True)
        if self._thread:
            self._thread.join(timeout=2)
