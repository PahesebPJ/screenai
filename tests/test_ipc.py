from __future__ import annotations

import json
import socket
import stat
import threading
import time

import pytest

from screenai.daemon import ipc


@pytest.fixture
def sock_path(tmp_path, monkeypatch):
    path = tmp_path / "s.sock"
    monkeypatch.setenv("SCREENAI_SOCKET", str(path))
    return path


@pytest.fixture
def serve(sock_path):
    servers: list[ipc.IPCServer] = []

    def _serve(handler=None):
        server = ipc.IPCServer(handler or (lambda req: {"ok": True, "echo": req}))
        server.start()
        servers.append(server)
        return server

    yield _serve
    for server in servers:
        server.stop()


def raw_exchange(path, payload: bytes) -> bytes:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(str(path))
        s.sendall(payload)
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        return buf


def test_socket_path_env_override(sock_path):
    assert ipc.socket_path() == sock_path


def test_socket_path_defaults_to_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("SCREENAI_SOCKET", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert ipc.socket_path() == tmp_path / "screenai.sock"


def test_socket_path_fallback_when_no_runtime_dir(monkeypatch):
    monkeypatch.delenv("SCREENAI_SOCKET", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/nonexistent-runtime-dir")
    assert ipc.socket_path().name == "screenai.sock"
    assert ipc.socket_path().parent.name.startswith("screenai-")


def test_ping_status_and_echo(serve):
    serve(lambda req: {"ok": True, "visible": True} if req["cmd"] == "status" else {"ok": True, "got": req})
    assert ipc.send({"cmd": "ping"})["pong"] is True
    assert ipc.is_running()
    assert ipc.send({"cmd": "status"}) == {"ok": True, "visible": True}
    assert ipc.send({"cmd": "ask", "text": "hola"})["got"]["text"] == "hola"


def test_unknown_command_and_bad_payloads(serve, sock_path):
    called = []
    serve(lambda req: called.append(req) or {"ok": True})
    assert ipc.send({"cmd": "format-disk"}) == {"ok": False, "error": "unknown command: format-disk"}
    assert json.loads(raw_exchange(sock_path, b"not json\n"))["ok"] is False
    assert json.loads(raw_exchange(sock_path, b'["cmd"]\n'))["ok"] is False
    assert json.loads(raw_exchange(sock_path, b'{"cmd": 5}\n'))["ok"] is False
    assert called == []


def test_handler_exception_becomes_error(serve):
    def boom(_req):
        raise RuntimeError("secret detail")

    serve(boom)
    assert ipc.send({"cmd": "status"}) == {"ok": False, "error": "internal error"}


def test_oversized_line_is_rejected(serve, sock_path):
    serve()
    reply = json.loads(raw_exchange(sock_path, b'{"cmd":"ask","text":"' + b"x" * (ipc.MAX_LINE + 10) + b'"}\n'))
    assert reply == {"ok": False, "error": "request too large"}
    assert ipc.is_running()


def test_socket_permissions_are_0600(serve, sock_path):
    serve()
    assert stat.S_IMODE(sock_path.stat().st_mode) == 0o600


def test_stop_removes_socket(serve, sock_path):
    server = serve()
    server.stop()
    assert not sock_path.exists()
    assert not ipc.is_running()


def test_stale_socket_is_replaced(serve, sock_path):
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(sock_path))
    stale.close()
    assert sock_path.exists()
    assert ipc.send({"cmd": "ping"}) is None
    serve()
    assert ipc.is_running()


def test_second_server_refuses_when_one_answers(serve):
    serve()
    with pytest.raises(ipc.AlreadyRunning):
        ipc.IPCServer(lambda _r: {"ok": True}).start()
    assert ipc.is_running()


def test_send_returns_none_when_not_running(sock_path):
    assert ipc.send({"cmd": "ping"}) is None
    assert not ipc.is_running()


def test_send_times_out_on_silent_server(sock_path):
    silent = socket.socket(socket.AF_UNIX)
    silent.bind(str(sock_path))
    silent.listen(1)
    try:
        start = time.monotonic()
        assert ipc.send({"cmd": "ping"}, timeout=0.3) is None
        assert time.monotonic() - start < 2
    finally:
        silent.close()


def test_peer_with_other_uid_is_dropped(serve, monkeypatch):
    serve()
    monkeypatch.setattr(ipc, "_peer_uid", lambda _sock: 0xFFFFFF)
    assert ipc.send({"cmd": "ping"}) is None


@pytest.mark.parametrize(("approved", "expected"), [(True, True), (False, False)])
def test_request_confirmation_round_trip(serve, approved, expected):
    seen = {}

    def handler(req):
        seen.update(req)
        return {"ok": True, "approved": approved}

    serve(handler)
    assert ipc.request_confirmation("Titulo", "Detalle", timeout=5) is expected
    assert seen["cmd"] == "confirm"
    assert (seen["title"], seen["detail"], seen["timeout"]) == ("Titulo", "Detalle", 5)


def test_request_confirmation_server_side_timeout_means_denied(serve):
    serve(lambda _req: {"ok": True, "approved": False})
    assert ipc.request_confirmation("t", "d", timeout=1) is False


def test_request_confirmation_client_gives_up_after_margin(serve, monkeypatch):
    release = threading.Event()
    serve(lambda _req: release.wait(5) and {"ok": True, "approved": True})
    monkeypatch.setattr(ipc, "CONFIRM_MARGIN", 0.2)
    start = time.monotonic()
    assert ipc.request_confirmation("t", "d", timeout=0.3) is None
    assert time.monotonic() - start < 2
    release.set()


def test_request_confirmation_none_when_daemon_unavailable(sock_path):
    assert ipc.request_confirmation("t", "d", timeout=1) is None


def test_request_confirmation_none_on_error_reply(serve):
    serve(lambda _req: {"ok": False, "error": "nope"})
    assert ipc.request_confirmation("t", "d", timeout=1) is None
