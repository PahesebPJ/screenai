from __future__ import annotations

import threading

import pytest

pytest.importorskip("gi")

try:
    from screenai.daemon import panel
except (ValueError, ImportError) as e:  # GTK 4 typelibs not installed
    pytest.skip(f"GTK4 unavailable: {e}", allow_module_level=True)

from screenai.errors import ProviderError, ScreenAIError
from screenai.providers.base import Media, Message, ToolCall, ToolResult


def test_module_exposes_entrypoints():
    assert callable(panel.main) and callable(panel.ensure_layer_shell_preload)
    assert panel.APP_ID == "dev.seb.screenai"


def test_preload_reexecs_once_with_library(monkeypatch):
    calls = []
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    monkeypatch.delenv(panel.ENV_NO_LAYER, raising=False)
    monkeypatch.setattr(panel, "_find_layer_shell_lib", lambda: "/usr/lib/libgtk4-layer-shell.so")
    monkeypatch.setattr(panel, "_wants_overlay", lambda: True)
    monkeypatch.setattr(panel.os, "execve", lambda exe, argv, env: calls.append((argv, env)))
    panel.ensure_layer_shell_preload(["--hidden"])
    argv, env = calls[0]
    assert argv[1:] == ["-P", "-m", "screenai.daemon.panel", "--hidden"]
    assert env["LD_PRELOAD"] == "/usr/lib/libgtk4-layer-shell.so"


def test_preload_noop_when_already_set_missing_or_disabled(monkeypatch):
    calls = []
    monkeypatch.setattr(panel.os, "execve", lambda *a: calls.append(a))
    monkeypatch.setattr(panel, "_find_layer_shell_lib", lambda: "/usr/lib/libgtk4-layer-shell.so")
    monkeypatch.setenv("LD_PRELOAD", "/usr/lib/libgtk4-layer-shell.so")
    assert panel.ensure_layer_shell_preload([]) is False
    monkeypatch.delenv("LD_PRELOAD")
    monkeypatch.setenv(panel.ENV_NO_LAYER, "1")
    assert panel.ensure_layer_shell_preload([]) is False
    monkeypatch.delenv(panel.ENV_NO_LAYER)
    monkeypatch.setattr(panel, "_find_layer_shell_lib", lambda: None)
    assert panel.ensure_layer_shell_preload([]) is False
    assert calls == []


def test_restore_ld_preload(monkeypatch):
    monkeypatch.setenv(panel.ENV_ORIG_PRELOAD, "")
    monkeypatch.setenv("LD_PRELOAD", "/usr/lib/libgtk4-layer-shell.so")
    panel._restore_ld_preload()
    assert "LD_PRELOAD" not in panel.os.environ
    monkeypatch.setenv(panel.ENV_ORIG_PRELOAD, "/other.so")
    panel._restore_ld_preload()
    assert panel.os.environ["LD_PRELOAD"] == "/other.so"


def test_trim_history_caps_and_starts_at_user_turn():
    msgs = []
    for i in range(15):
        msgs.append(Message(role="user", text=f"q{i}"))
        msgs.append(Message(role="assistant", text=f"a{i}"))
    trimmed = panel.trim_history(msgs, limit=7)
    assert len(trimmed) <= 7 and trimmed[0].role == "user"
    assert trimmed[-1].text == "a14"


def test_trim_history_keeps_tool_pairs_together():
    call = ToolCall(id="1", name="t", arguments={})
    msgs = [Message(role="user", text="old"), Message(role="assistant", tool_calls=[call]),
            Message(role="tool", tool_results=[ToolResult(call_id="1", name="t", content="x")]),
            Message(role="assistant", text="done"), Message(role="user", text="new"),
            Message(role="assistant", text="ok")]
    trimmed = panel.trim_history(msgs, limit=5)
    assert [m.text for m in trimmed] == ["new", "ok"]


def test_trim_history_keeps_only_newest_images():
    shot = Media(data=b"x" * 10, mime="image/jpeg")
    msgs = [Message(role="user", text="a", images=[shot]), Message(role="assistant", text="r"),
            Message(role="user", text="b", images=[shot]), Message(role="assistant", text="r2")]
    trimmed = panel.trim_history(msgs)
    assert [bool(m.images) for m in trimmed] == [False, False, True, False]


def test_describe_error_variants():
    redact = lambda s: s.replace("SECRET-KEY", "***")
    provider = ProviderError("auth", "bad SECRET-KEY", provider="gemini", model="m")
    assert "***" in panel.describe_error(provider, redact) and "SECRET-KEY" not in panel.describe_error(provider, redact)
    assert panel.describe_error(ScreenAIError("fallo claro"), redact) == "fallo claro"
    generic = panel.describe_error(ValueError("token SECRET-KEY"), redact)
    assert generic.startswith("Error inesperado (ValueError)") and "SECRET-KEY" not in generic


def test_confirm_request_settles_once():
    req = panel.ConfirmRequest("t", "d")
    assert req.settle("approved") and not req.settle("timeout")
    assert req.approved and req.event.is_set()


def test_panel_confirmer_delegates_with_timeout():
    seen = []
    confirmer = panel.PanelConfirmer(lambda t, d, timeout: seen.append((t, d, timeout)) or True)
    assert confirmer.confirm("Titulo", "Abrir algo") is True
    assert seen == [("Titulo", "Abrir algo", panel.CONFIRM_TIMEOUT)]


def test_confirm_request_unblocks_waiter_thread():
    req = panel.ConfirmRequest("t", "d")
    result = []
    waiter = threading.Thread(target=lambda: result.append(req.event.wait(2) and req.approved))
    waiter.start()
    req.settle("denied")
    waiter.join(2)
    assert result == [False]


def test_window_style_skips_layer_shell(monkeypatch):
    calls = []
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    monkeypatch.delenv(panel.ENV_NO_LAYER, raising=False)
    monkeypatch.setattr(panel, "_find_layer_shell_lib", lambda: "/usr/lib/libgtk4-layer-shell.so")
    monkeypatch.setattr(panel, "_wants_overlay", lambda: False)
    monkeypatch.setattr(panel.os, "execve", lambda *a: calls.append(a))
    assert panel.ensure_layer_shell_preload([]) is False and calls == []


def test_wants_overlay_reads_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENAI_CONFIG_DIR", str(tmp_path))
    assert panel._wants_overlay() is False
    (tmp_path / "config.toml").write_text('[ui]\npanel_style = "overlay"\n')
    assert panel._wants_overlay() is True
