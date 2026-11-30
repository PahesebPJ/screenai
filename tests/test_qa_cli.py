"""End-to-end CLI tests: screenai.cli.main with a temp --config and a scripted FakeProvider."""
from __future__ import annotations

import io
import json
import stat
import tomllib

import pytest
from conftest import FakeProvider

from screenai import cli, providers
from screenai import config as cfgmod
from screenai.errors import ProviderError
from screenai.providers.base import Turn
from screenai.tools.base import DenyAll

SECRET = "sk-test-SECRETKEY-1234567890"


@pytest.fixture
def cfg_path(tmp_path):
    return tmp_path / "cli" / "config.toml"


def write_cfg(path, raw):
    raw.setdefault("memory", {})["enabled"] = False
    raw.setdefault("capture", {})["dir"] = str(path.parent / "cap")
    cfgmod.save(raw, path, backup=False)


@pytest.fixture
def fake_cli(monkeypatch):
    """Patch cfgmod.load so every Config the CLI builds gets FakeProviders pre-installed."""
    fakes: dict[str, FakeProvider] = {}
    scripts: dict[str, list] = {}
    real_load = cfgmod.load

    def load(path=None):
        c = real_load(path)
        for name, script in scripts.items():
            fakes[name] = FakeProvider(name, list(script))
            providers._cache[providers.cache_key(name, c)] = fakes[name]
        return c

    monkeypatch.setattr(cfgmod, "load", load)
    monkeypatch.setattr(cli, "_confirmer", lambda config, mode: DenyAll())

    def setup(**by_provider):
        scripts.update(by_provider)
        return fakes
    return setup


def run(argv, cfg_path, capsys):
    code = cli.main(["--config", str(cfg_path), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


# -- ask ---------------------------------------------------------------------
def test_ask_happy_path_writes_response(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[Turn("Hola mundo")])
    code, out, _err = run(["ask", "hola"], cfg_path, capsys)
    assert code == 0 and out.strip() == "Hola mundo"
    assert (cfg_path.parent / "cap" / "response.txt").read_text() == "Hola mundo\n"


def test_ask_json_shape(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[Turn("ok")])
    code, out, _ = run(["ask", "--json", "hola"], cfg_path, capsys)
    data = json.loads(out)
    assert code == 0
    assert set(data) == {"text", "model", "escalated", "actions"}
    assert data["text"] == "ok" and data["escalated"] is False and data["actions"] == []
    assert data["model"].startswith("gemini:")


def test_ask_empty_input_is_friendly_error(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[])
    code, _out, err = run(["ask"], cfg_path, capsys)
    assert code == 1 and "pregunta" in err


def test_ask_empty_model_text_says_listo(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[Turn("")])
    code, out, _ = run(["ask", "x"], cfg_path, capsys)
    assert code == 0 and out.strip() == "Listo."


def test_ask_provider_error_redacts_key_everywhere(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {"providers": {"gemini": {"api_key": SECRET}}})
    fake_cli(gemini=[ProviderError("auth", f"bad key {SECRET} rejected")])
    code, out, err = run(["ask", "hola"], cfg_path, capsys)
    assert code == 1
    assert SECRET not in out and SECRET not in err and "***" in err
    cap = cfg_path.parent / "cap"
    assert (cap / "error.txt").exists() and SECRET not in (cap / "error.txt").read_text()
    assert not (cap / "response.txt").exists()
    for f in cap.iterdir():
        assert SECRET not in f.read_text(errors="ignore")


def test_ask_notify_error_is_redacted(cfg_path, capsys, fake_cli, monkeypatch):
    write_cfg(cfg_path, {"providers": {"gemini": {"api_key": SECRET}}})
    fake_cli(gemini=[ProviderError("auth", f"bad {SECRET}")])
    sent = []
    import screenai.notify as notifymod
    monkeypatch.setattr(notifymod, "notify", lambda *a, **k: sent.append((a, k)))
    code, _, _ = run(["ask", "--notify", "hola"], cfg_path, capsys)
    assert code == 1 and sent and all(SECRET not in str(s) for s in sent)


def test_ask_verbose_events_do_not_leak_key(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {"providers": {"gemini": {"api_key": SECRET}}})
    fake_cli(gemini=[Turn("hola")])
    code, out, err = run(["ask", "-v", "hola"], cfg_path, capsys)
    assert code == 0 and SECRET not in out + err


def test_ask_screen_capture_failure_exits_1(cfg_path, capsys, fake_cli, monkeypatch):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[Turn("never")])
    from screenai.tools import screen

    def boom(config):
        raise RuntimeError("grim no está instalado")
    monkeypatch.setattr(screen, "capture", boom)
    code, _, err = run(["ask", "--screen", "mira"], cfg_path, capsys)
    assert code == 1 and "grim" in err


def test_ask_stdin_dash(cfg_path, capsys, fake_cli, monkeypatch):
    write_cfg(cfg_path, {})
    fakes = fake_cli(gemini=[Turn("ok")])
    monkeypatch.setattr("sys.stdin", io.StringIO("desde stdin\n"))
    code, *_ = run(["ask", "-"], cfg_path, capsys)
    assert code == 0
    assert fakes["gemini"].calls[0]["messages"][-1].text == "desde stdin"


def test_ask_double_dash_passes_flag_like_text(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fakes = fake_cli(gemini=[Turn("ok")])
    code, *_ = run(["ask", "--", "--screen", "algo"], cfg_path, capsys)
    assert code == 0
    last = fakes["gemini"].calls[0]["messages"][-1]
    assert last.text == "--screen algo" and last.images == []


# -- config ------------------------------------------------------------------
def test_config_set_get_unset_roundtrip(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["config", "set", "ui.notification_duration", "5000"], cfg_path, capsys)[0] == 0
    code, out, _ = run(["config", "get", "ui.notification_duration"], cfg_path, capsys)
    assert code == 0 and json.loads(out) == 5000
    assert run(["config", "unset", "ui.notification_duration"], cfg_path, capsys)[0] == 0
    code, out, _ = run(["config", "get", "ui.notification_duration"], cfg_path, capsys)
    assert json.loads(out) == 12000
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600


def test_config_get_missing_key(cfg_path, capsys):
    write_cfg(cfg_path, {})
    code, _, err = run(["config", "get", "no.such.key"], cfg_path, capsys)
    assert code == 1 and "no encontrada" in err
    assert run(["config", "get"], cfg_path, capsys)[0] == 1


def test_config_set_api_key_refused_and_not_written(cfg_path, capsys):
    write_cfg(cfg_path, {})
    before = cfg_path.read_text()
    code, _, err = run(["config", "set", "providers.gemini.api_key", SECRET], cfg_path, capsys)
    assert code == 1 and "provider key" in err
    assert cfg_path.read_text() == before and SECRET not in err


def test_config_show_get_and_provider_show_mask_key(cfg_path, capsys):
    write_cfg(cfg_path, {"providers": {"claude": {"api_key": SECRET}}})
    for argv in (["config", "show"], ["config", "get", "providers.claude.api_key"], ["provider", "show"]):
        _, out, err = run(argv, cfg_path, capsys)
        assert SECRET not in out + err


def test_config_validate_ok_and_bad(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["config", "validate"], cfg_path, capsys)[0] == 0
    run(["config", "set", "models.mode", "bogus"], cfg_path, capsys)
    code, out, _ = run(["config", "validate"], cfg_path, capsys)
    assert code == 1 and "models.mode" in out


def test_config_set_string_with_toml_special_chars_roundtrips(cfg_path, capsys):
    write_cfg(cfg_path, {})
    run(["config", "set", "models.fixed", 'claude:we"ird\\name'], cfg_path, capsys)
    assert tomllib.loads(cfg_path.read_text())["models"]["fixed"] == 'claude:we"ird\\name'


LEGACY = f'''[api]
provider = "gemini"
api_key = "{SECRET}"
model = "gemini-2.0-flash"

[capture]
mode = "screen"
output = "x"
'''


def test_config_migrate_keeps_key_and_makes_private_backup(cfg_path, capsys):
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(LEGACY)
    _, out, _ = run(["config", "validate"], cfg_path, capsys)
    assert "migrate" in out
    code, out, err = run(["config", "migrate"], cfg_path, capsys)
    assert code == 0 and SECRET not in out + err
    new = tomllib.loads(cfg_path.read_text())
    assert "api" not in new and new["providers"]["gemini"]["api_key"] == SECRET
    assert new["models"]["gemini"]["fast"] == "gemini-2.0-flash"
    assert "mode" not in new.get("capture", {})
    bak = cfg_path.with_suffix(".toml.bak")
    assert bak.exists() and stat.S_IMODE(bak.stat().st_mode) == 0o600
    assert bak.read_text() == LEGACY
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    run(["model", "set", "fast", "gemini-4-hydrogen"], cfg_path, capsys)
    legacy = cfg_path.with_suffix(".toml.v1.bak")
    assert legacy.read_text() == LEGACY and stat.S_IMODE(legacy.stat().st_mode) == 0o600
    code, out, _ = run(["config", "migrate"], cfg_path, capsys)
    assert code == 0 and "v2" in out


def test_config_init_refuses_overwrite_without_force(cfg_path, capsys):
    write_cfg(cfg_path, {"providers": {"gemini": {"api_key": SECRET}}})
    code, *_ = run(["config", "init"], cfg_path, capsys)
    assert code == 1 and SECRET in cfg_path.read_text()
    assert run(["config", "init", "--force"], cfg_path, capsys)[0] == 0
    assert SECRET not in cfg_path.read_text()


def test_invalid_toml_is_friendly(cfg_path, capsys):
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("[models\nmode = ")
    code, _, err = run(["config", "show"], cfg_path, capsys)
    assert code == 1 and "inválido" in err


def test_provider_key_stdin_stores_and_never_echoes(cfg_path, capsys, monkeypatch):
    write_cfg(cfg_path, {})
    monkeypatch.setattr("sys.stdin", io.StringIO(SECRET + "\n"))
    code, out, err = run(["provider", "key", "claude", "--stdin"], cfg_path, capsys)
    assert code == 0 and SECRET not in out + err
    assert tomllib.loads(cfg_path.read_text())["providers"]["claude"]["api_key"] == SECRET
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600


def test_provider_key_empty_and_unknown(cfg_path, capsys, monkeypatch):
    write_cfg(cfg_path, {})
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert run(["provider", "key", "claude", "--stdin"], cfg_path, capsys)[0] == 1
    assert run(["provider", "key", "ollama", "--stdin"], cfg_path, capsys)[0] == 1


# -- model / actions / site --------------------------------------------------
def test_model_mode_fixed_ollama_with_colons(cfg_path, capsys):
    write_cfg(cfg_path, {})
    code, _, _ = run(["model", "mode", "fixed", "ollama:qwen3:8b"], cfg_path, capsys)
    assert code == 0
    c = cfgmod.load(cfg_path)
    assert c.get("models.mode") == "fixed" and c.get("models.fixed") == "ollama:qwen3:8b"
    _, out, _ = run(["model", "show"], cfg_path, capsys)
    assert "ollama:qwen3:8b" in out
    assert run(["model", "mode", "auto"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("models.mode") == "auto"


def test_model_mode_fixed_requires_model(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["model", "mode", "fixed"], cfg_path, capsys)[0] == 1
    assert cfgmod.load(cfg_path).get("models.mode") == "auto"


def test_model_mode_fixed_empty_string_does_not_corrupt(cfg_path, capsys):
    write_cfg(cfg_path, {})
    code, *_ = run(["model", "mode", "fixed", ""], cfg_path, capsys)
    assert code == 1
    assert cfgmod.load(cfg_path).get("models.mode") == "auto"


def test_model_set_and_bad_tier(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["model", "set", "deep", "gemini-x"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("models.gemini.deep") == "gemini-x"
    assert run(["model", "set", "deep", "o3", "--provider", "openai"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("models.openai.deep") == "o3"
    assert run(["model", "set", "medium", "x"], cfg_path, capsys)[0] == 1
    assert run(["model", "set", "fast"], cfg_path, capsys)[0] == 1


def test_model_fallback_and_provider(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["model", "fallback", "claude:claude-sonnet-5-5", "ollama:qwen3:8b"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("models.fallback") == ["claude:claude-sonnet-5-5", "ollama:qwen3:8b"]
    assert run(["model", "fallback"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("models.fallback") == []
    with pytest.raises(SystemExit):
        run(["model", "provider", "nope", "--provider", "nope"], cfg_path, capsys)


def test_model_provider_unknown_value(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["model", "provider", "nope"], cfg_path, capsys)[0] == 1


def test_model_list_uses_provider(cfg_path, capsys, fake_cli):
    write_cfg(cfg_path, {})
    fake_cli(gemini=[])
    code, out, _ = run(["model", "list"], cfg_path, capsys)
    assert code == 0 and out.split() == ["fake-a", "fake-b"]


def test_actions_set_rejects_bad_policy(cfg_path, capsys):
    write_cfg(cfg_path, {})
    code, _, err = run(["actions", "set", "open_site", "maybe"], cfg_path, capsys)
    assert code == 1 and "ask|allow|deny" in err
    assert cfgmod.load(cfg_path).get("actions.open_site") == "ask"
    assert run(["actions", "set", "open_site"], cfg_path, capsys)[0] == 1
    assert run(["actions", "set", "open_site", "allow"], cfg_path, capsys)[0] == 0
    assert cfgmod.load(cfg_path).get("actions.open_site") == "allow"


def test_actions_list_shows_policies(cfg_path, capsys):
    write_cfg(cfg_path, {})
    code, out, _ = run(["actions", "list"], cfg_path, capsys)
    assert code == 0 and "capture_screen" in out and "allow" in out


@pytest.mark.parametrize("url", ["ftp://x/{q}", "javascript:alert({q})", "https://x.com/search",
                                 "file:///etc/{q}", "x.com/{q}"])
def test_site_add_rejects_bad_urls(cfg_path, capsys, url):
    write_cfg(cfg_path, {})
    code, *_ = run(["site", "add", "foo", url], cfg_path, capsys)
    assert code == 1
    assert "foo" not in (cfgmod.load(cfg_path).get("sites") or {})


def test_site_add_list_rm(cfg_path, capsys):
    write_cfg(cfg_path, {})
    assert run(["site", "add", "MySite", "https://x.com/?q={q}"], cfg_path, capsys)[0] == 0
    _, out, _ = run(["site", "list"], cfg_path, capsys)
    assert "mysite" in out
    assert run(["site", "rm", "MySite"], cfg_path, capsys)[0] == 0
    assert "mysite" not in (cfgmod.load(cfg_path).get("sites") or {})
    assert run(["site", "add", "onlyname"], cfg_path, capsys)[0] == 1


def test_no_command_prints_help(cfg_path, capsys):
    code, out, _ = run([], cfg_path, capsys)
    assert code == 0 and "usage" in out.lower()
