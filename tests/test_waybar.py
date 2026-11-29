from __future__ import annotations

import json

import pytest

from screenai import cli
from screenai.daemon import ipc, waybar

SAMPLE = """{
  // Waybar sample mirroring the real config layout
  "reload_style_on_change": true,
  "layer": "top",
  "modules-left": ["custom/omarchy", "hyprland/workspaces"],
  "modules-right": [
    "group/tray-expander",
    "bluetooth",
    "custom/wavepill", // keep the pill
    "pulseaudio",
    "battery"
  ],
  /* block comment with "modules-right": ["custom/screenai"] inside */
  "custom/wavepill": {
    "exec": "wavepill status",
    "signal": 11
  },
  "tray": {
    "icon-size": 12 // trailing comment
  } // end
}
"""


@pytest.fixture(autouse=True)
def no_real_waybar(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        raise AssertionError(f"tests must not run external commands: {cmd}")

    monkeypatch.setattr(waybar.subprocess, "run", fake_run)
    return calls


@pytest.fixture
def sock_path(tmp_path, monkeypatch):
    path = tmp_path / "s.sock"
    monkeypatch.setenv("SCREENAI_SOCKET", str(path))
    return path


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.jsonc"
    path.write_text(SAMPLE)
    return path


def parse(text: str):
    return waybar._loads(text)


# ── status ───────────────────────────────────────────────────────────────────
def test_status_stopped_when_no_daemon(sock_path):
    data = waybar.status()
    assert data["alt"] == data["class"] == "stopped"
    assert data["text"] == waybar.ICON
    json.dumps(data)


@pytest.mark.parametrize(("reply", "state"), [
    ({"ok": True, "visible": False, "busy": False}, "hidden"),
    ({"ok": True, "visible": True, "busy": False}, "shown"),
    ({"ok": True, "visible": True, "busy": True}, "busy"),
])
def test_status_reflects_daemon_state(sock_path, reply, state):
    server = ipc.IPCServer(lambda _req: reply)
    server.start()
    try:
        data = waybar.status()
    finally:
        server.stop()
    assert data["alt"] == data["class"] == state
    assert data["tooltip"]


def test_cli_status_never_raises_and_prints_json(sock_path, capsys, monkeypatch):
    assert cli.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == "stopped"

    def broken(*_a, **_kw):
        raise OSError("boom")

    monkeypatch.setattr(ipc, "send", broken)
    assert cli.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["alt"] == "stopped"


def test_refresh_signals_waybar_by_exact_name(monkeypatch):
    seen = []
    monkeypatch.setattr(waybar.subprocess, "run", lambda cmd, **_kw: seen.append(cmd))
    waybar.refresh()
    waybar.reload()
    assert seen == [["pkill", f"-RTMIN+{waybar.SIGNAL}", "-x", "waybar"], ["pkill", "-USR2", "-x", "waybar"]]


# ── snippet ──────────────────────────────────────────────────────────────────
def test_snippet_has_expected_fields():
    module = json.loads("{" + waybar.snippet() + "}")["custom/screenai"]
    assert module["return-type"] == "json"
    assert module["signal"] == waybar.SIGNAL == 12
    assert module["interval"] == 10
    assert module["exec"].endswith("screenai status")
    assert module["on-click"].endswith("screenai chat")
    assert module["on-click-right"].endswith("screenai panel quit")


# ── install ──────────────────────────────────────────────────────────────────
def test_install_places_module_after_wavepill_and_keeps_comments(config_file):
    reloads = []
    result = waybar.install(config_file, assume_yes=True, echo=lambda _m: None, reload_fn=lambda: reloads.append(1))
    assert result == "installed" and reloads == [1]
    text = config_file.read_text()
    data = parse(text)
    assert data["modules-right"] == ["group/tray-expander", "bluetooth", "custom/wavepill", "custom/screenai",
                                     "pulseaudio", "battery"]
    assert data["custom/screenai"]["signal"] == 12
    assert data["tray"] == {"icon-size": 12}
    assert "// keep the pill" in text and "// Waybar sample" in text and "// trailing comment" in text
    assert text.index('"custom/wavepill",') < text.index('    "custom/screenai",')
    assert (config_file.parent / "config.jsonc.bak-screenai").read_text() == SAMPLE


def test_install_is_idempotent(config_file):
    waybar.install(config_file, assume_yes=True, echo=lambda _m: None, reload_fn=lambda: None)
    once = config_file.read_text()
    reloads = []
    result = waybar.install(config_file, assume_yes=True, echo=lambda _m: None, reload_fn=lambda: reloads.append(1))
    assert result == "unchanged" and reloads == []
    assert config_file.read_text() == once
    data = parse(once)
    assert data["modules-right"].count("custom/screenai") == 1 and "custom/screenai" in data


def test_declined_prompt_leaves_file_untouched(config_file):
    prompts = []

    def refuse(prompt):
        prompts.append(prompt)
        return ""

    result = waybar.install(config_file, input_fn=refuse, echo=lambda _m: None, reload_fn=lambda: pytest.fail("reload"))
    assert result == "declined"
    assert config_file.read_text() == SAMPLE
    assert not (config_file.parent / "config.jsonc.bak-screenai").exists()
    assert prompts == [f"¿Modificar {config_file}? [s/N] "]


def test_confirmed_prompt_installs(config_file):
    result = waybar.install(config_file, input_fn=lambda _p: "s", echo=lambda _m: None, reload_fn=lambda: None)
    assert result == "installed"
    assert "custom/screenai" in parse(config_file.read_text())


def test_install_shows_diff_before_asking(config_file):
    out: list[str] = []
    waybar.install(config_file, input_fn=lambda _p: "n", echo=out.append)
    assert '+    "custom/screenai",' in "\n".join(out)


def test_existing_backup_is_not_overwritten(config_file):
    first = config_file.parent / "config.jsonc.bak-screenai"
    first.write_text("original")
    waybar.install(config_file, assume_yes=True, echo=lambda _m: None, reload_fn=lambda: None)
    assert first.read_text() == "original"
    assert len(list(config_file.parent.glob("config.jsonc.bak-screenai*"))) == 2


def test_anchor_last_in_list_gets_comma():
    text = '{\n  "modules-right": [\n    "a",\n    "custom/wavepill"\n  ]\n}\n'
    data = parse(waybar.apply_to_text(text))
    assert data["modules-right"] == ["a", "custom/wavepill", "custom/screenai"]
    assert "custom/screenai" in data


def test_without_wavepill_module_goes_first():
    text = '{\n  "modules-right": [\n    "a", // note\n    "b"\n  ],\n  "x": 1,\n}\n'
    data = parse(waybar.apply_to_text(text))
    assert data["modules-right"][0] == "custom/screenai"
    assert data["x"] == 1


def test_inline_list_and_minified_object():
    text = '{"modules-right": ["a", "custom/wavepill", "b"], "x": {"y": 1}}'
    data = parse(waybar.apply_to_text(text))
    assert data["modules-right"] == ["a", "custom/wavepill", "custom/screenai", "b"]
    assert data["x"] == {"y": 1}
    empty = parse(waybar.apply_to_text('{"modules-right": []}'))
    assert empty["modules-right"] == ["custom/screenai"]


def test_module_listed_but_not_defined_only_adds_definition():
    text = '{\n  "modules-right": ["custom/screenai"]\n}\n'
    updated = waybar.apply_to_text(text)
    assert parse(updated)["modules-right"] == ["custom/screenai"]
    assert "exec" in parse(updated)["custom/screenai"]


def test_missing_modules_right_is_an_error(tmp_path):
    path = tmp_path / "c.jsonc"
    path.write_text('{"layer": "top"}')
    with pytest.raises(waybar.WaybarError):
        waybar.install(path, assume_yes=True, echo=lambda _m: None, reload_fn=lambda: None)
    assert path.read_text() == '{"layer": "top"}'


def test_missing_file_is_an_error(tmp_path):
    with pytest.raises(waybar.WaybarError):
        waybar.install(tmp_path / "nope.jsonc", assume_yes=True)


def test_default_path_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SCREENAI_WAYBAR_CONFIG", str(tmp_path / "x.jsonc"))
    assert waybar.default_path() == tmp_path / "x.jsonc"
    monkeypatch.delenv("SCREENAI_WAYBAR_CONFIG")
    assert waybar.default_path().name == "config.jsonc"
