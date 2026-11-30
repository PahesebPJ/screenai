import pytest

from screenai.agent import Agent
from screenai.providers.base import ToolCall, Turn
from screenai.tools import apps
from screenai.tools.base import AllowAll, DenyAll, ToolArgumentError, ToolContext


def _desktop(path, name, *, extra="", kind="Application", exec_line="Exec=/bin/true"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Desktop Entry]\nType={kind}\nName={name}\n{exec_line}\n{extra}\n", encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    user = home / "data"
    sysdir = tmp_path / "sys"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(user))
    monkeypatch.setenv("XDG_DATA_DIRS", str(sysdir))
    monkeypatch.setattr(apps, "FLATPAK_SYSTEM_DIR", tmp_path / "flatpak-system")
    apps.reset_index()
    yield user / "applications", sysdir / "applications"
    apps.reset_index()


@pytest.fixture
def launched(monkeypatch):
    out: list[apps.DesktopApp] = []
    monkeypatch.setattr(apps, "_launch", out.append)
    return out


def test_index_parsing(env):
    _user, system = env
    _desktop(system / "firefox.desktop", "Firefox", extra="Name[es]=Navegador Firefox\nKeywords=web;browser;")
    _desktop(system / "hidden.desktop", "Hidden App", extra="NoDisplay=true")
    _desktop(system / "gone.desktop", "Gone App", extra="Hidden=true")
    _desktop(system / "link.desktop", "A Link", kind="Link")
    _desktop(system / "sub" / "dir" / "tool.desktop", "Nested Tool")
    (system / "broken.desktop").write_text("not an ini file\n[[[", encoding="utf-8")
    (system / "binary.desktop").write_bytes(b"\xff\xfe\x00[Desktop Entry]\nName=\x80")
    (system / "empty.desktop").write_text("", encoding="utf-8")
    (system / "noname.desktop").write_text("[Desktop Entry]\nType=Application\n", encoding="utf-8")
    index = {a.desktop_id: a for a in apps.build_index()}
    assert set(index) == {"firefox.desktop", "sub-dir-tool.desktop"}
    fox = index["firefox.desktop"]
    assert fox.name == "Firefox" and "Navegador Firefox" in fox.aliases and "browser" in fox.keywords


def test_user_dir_shadows_system_even_when_hidden(env):
    user, system = env
    _desktop(user / "editor.desktop", "My Editor")
    _desktop(system / "editor.desktop", "System Editor")
    _desktop(user / "old.desktop", "Old", extra="NoDisplay=true")
    _desktop(system / "old.desktop", "Old System")
    names = {a.name for a in apps.get_index()}
    assert names == {"My Editor"}


def test_percent_and_semicolons_in_values_do_not_break_parsing(env):
    _user, system = env
    _desktop(system / "p.desktop", "100% Pure", exec_line="Exec=sh -c 'echo %f; id'")
    assert [a.name for a in apps.get_index()] == ["100% Pure"]


def _index(env, *names):
    _user, system = env
    for n in names:
        _desktop(system / f"{n.casefold().replace(' ', '-')}.desktop", n)
    return apps.build_index()


def test_matching_tiers(env):
    _user, system = env
    _desktop(system / "firefox.desktop", "Firefox", extra="Name[es]=Navegador")
    _desktop(system / "firefox-esr.desktop", "Firefox ESR")
    _desktop(system / "spotify.desktop", "Spotify", extra="Keywords=music;audio;")
    _desktop(system / "org.gnome.Calculator.desktop", "Calculadora", extra="GenericName=Calculator")
    _desktop(system / "code.desktop", "Visual Studio Code")
    index = apps.build_index()
    assert [a.name for a in apps.find_apps(index, "firefox")] == ["Firefox"]
    assert [a.name for a in apps.find_apps(index, "FIREFOX ")] == ["Firefox"]
    assert [a.name for a in apps.find_apps(index, "spotify")] == ["Spotify"]
    assert [a.name for a in apps.find_apps(index, "navegador")] == ["Firefox"]
    assert [a.name for a in apps.find_apps(index, "calculadora")] == ["Calculadora"]
    assert [a.name for a in apps.find_apps(index, "calculator")] == ["Calculadora"]
    assert [a.name for a in apps.find_apps(index, "studio")] == ["Visual Studio Code"]
    assert [a.name for a in apps.find_apps(index, "music")] == ["Spotify"]
    assert [a.name for a in apps.find_apps(index, "visual studio code")] == ["Visual Studio Code"]
    assert [a.name for a in apps.find_apps(index, "VisualStudioCode")] == ["Visual Studio Code"]
    assert apps.find_apps(index, "nonexistent") == []
    assert apps.find_apps(index, "  ") == []


def test_accent_insensitive_match(env):
    _user, system = env
    _desktop(system / "mu.desktop", "Música")
    assert [a.name for a in apps.find_apps(apps.build_index(), "musica")] == ["Música"]


def test_ambiguous_and_unknown(env, launched):
    _user, system = env
    for n in ("Firefox", "Firefox ESR", "Firefox Developer Edition"):
        _desktop(system / f"{n.replace(' ', '-')}.desktop", n)
    for i in range(7):
        _desktop(system / f"zed{i}.desktop", f"Zed Editor {i}")
    tool = apps.tools(None)[0]
    assert tool.describe({"name": "Firefox"}) == "Abrir la aplicación «Firefox» (Firefox.desktop)"
    with pytest.raises(ToolArgumentError) as ei:
        tool.describe({"name": "zed"})
    assert ei.value.args[0].count("«") == 5
    out = tool.run({"name": "zed"}, ToolContext(config=None))
    assert out.is_error and "ambiguo" in out.text
    out = tool.run({"name": "nothing here"}, ToolContext(config=None))
    assert out.is_error and "no encontré" in out.text
    assert launched == []


def test_duplicate_display_names_are_not_ambiguous(env):
    user, system = env
    _desktop(user / "spotify.desktop", "Spotify")
    _desktop(system / "com.spotify.Client.desktop", "Spotify")
    matches = apps.find_apps(apps.get_index(), "spotify")
    assert [a.desktop_id for a in matches] == ["spotify.desktop"]


@pytest.mark.parametrize("args", [{}, {"name": ""}, {"name": 3}, {"name": "x" * 101}])
def test_describe_rejects_bad_args(env, args):
    with pytest.raises(ToolArgumentError):
        apps.tools(None)[0].describe(args)


def test_run_launches_resolved_app_only(env, launched):
    _user, system = env
    _desktop(system / "spotify.desktop", "Spotify")
    out = apps.tools(None)[0].run({"name": "spotify"}, ToolContext(config=None))
    assert not out.is_error
    assert [a.desktop_id for a in launched] == ["spotify.desktop"]


def test_missing_launcher_error(env, monkeypatch):
    _user, system = env
    _desktop(system / "spotify.desktop", "Spotify")

    def boom(_app):
        raise FileNotFoundError("gtk-launch")

    monkeypatch.setattr(apps, "_launch", boom)
    out = apps.tools(None)[0].run({"name": "spotify"}, ToolContext(config=None))
    assert out.is_error


def _app(path="/x/spotify.desktop", desktop_id="spotify.desktop"):
    from pathlib import Path
    return apps.DesktopApp(desktop_id=desktop_id, path=Path(path), name="Spotify")


@pytest.mark.parametrize(("uwsm", "which", "expected"), [
    (True, {"gtk-launch", "gio", "uwsm-app"}, ["uwsm-app", "--", "spotify.desktop"]),
    (False, {"gtk-launch", "gio"}, ["gtk-launch", "spotify"]),
    (False, {"gio"}, ["gio", "launch", "/x/spotify.desktop"]),
    (False, set(), None),
])
def test_launch_command_choice(monkeypatch, uwsm, which, expected):
    monkeypatch.setattr(apps, "_uwsm_ready", lambda: uwsm)
    monkeypatch.setattr(apps.shutil, "which", lambda n: f"/usr/bin/{n}" if n in which else None)
    assert apps._launch_command(_app()) == expected


def test_launch_detaches_and_never_uses_shell(monkeypatch):
    calls = []

    class FakeProc:
        def wait(self):
            return 0

    monkeypatch.setattr(apps, "_launch_command", lambda _a: ["gtk-launch", "spotify"])
    monkeypatch.setattr(apps.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)) or FakeProc())
    apps._launch(_app())
    cmd, kw = calls[0]
    assert cmd == ["gtk-launch", "spotify"] and kw["start_new_session"] is True and not kw.get("shell")


def test_launch_without_any_launcher_raises(monkeypatch):
    monkeypatch.setattr(apps, "_launch_command", lambda _a: None)
    with pytest.raises(FileNotFoundError):
        apps._launch(_app())


# ── agent end to end ─────────────────────────────────────────────────────────
def _agent(make_config, install_fake, confirmer):
    cfg = make_config()
    call = ToolCall("c1", "launch_app", {"name": "spotify"})
    install_fake(cfg, "gemini", [Turn("", tool_calls=[call]), Turn("hecho")])
    return Agent(cfg, confirmer=confirmer)


def test_agent_denied_never_launches(env, make_config, install_fake, launched):
    _desktop(env[1] / "spotify.desktop", "Spotify")
    res = _agent(make_config, install_fake, DenyAll()).ask("abre spotify")
    assert launched == [] and res.actions[0]["status"] == "rejected"


def test_agent_allowed_launches(env, make_config, install_fake, launched):
    _desktop(env[1] / "spotify.desktop", "Spotify")
    res = _agent(make_config, install_fake, AllowAll()).ask("abre spotify")
    assert [a.desktop_id for a in launched] == ["spotify.desktop"]
    assert res.actions[0]["description"] == "Abrir la aplicación «Spotify» (spotify.desktop)"
