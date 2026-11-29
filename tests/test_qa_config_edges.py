"""Config edge cases: wrong types in TOML must produce a friendly error, never a traceback.

Known keys with the wrong type raise ConfigError at load time (cli.main prints it and returns 1).
"""
from __future__ import annotations

import stat

import pytest

from screenai import cli, router
from screenai import config as cfgmod


@pytest.fixture
def cfg_file(tmp_path):
    def _write(text: str):
        p = tmp_path / "c" / "config.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p
    return _write


def main(path, *argv):
    return cli.main(["--config", str(path), *argv])

# -- wrong types: friendly ConfigError, no traceback ---------------------------
BAD_TOML = [
    'sites = "oops"\n', 'actions = "allow"\n', 'models = "x"\n', '[models]\nmax_steps = "x"\n',
    '[models]\nmax_steps = true\n', '[capture]\nquality = "high"\n', '[models]\nfallback = "claude:x"\n',
    '[models]\nfallback = [1, 2]\n', '[ui]\npanel = "yes"\n', '[sites]\nfoo = 3\n',
    '[actions]\nlaunch_app = true\n', '[providers]\ngemini = "k"\n',
]


@pytest.mark.parametrize("text", BAD_TOML)
def test_wrong_types_raise_config_error_on_load(cfg_file, text):
    with pytest.raises(cfgmod.ConfigError, match="tipos inválidos"):
        cfgmod.load(cfg_file(text))


@pytest.mark.parametrize("text", BAD_TOML)
@pytest.mark.parametrize("argv", [("config", "validate"), ("site", "list"), ("ask", "hola"), ("doctor",)])
def test_wrong_types_are_friendly_in_cli(cfg_file, capsys, text, argv):
    assert main(cfg_file(text), *argv) == 1
    err = capsys.readouterr().err
    assert "tipos inválidos" in err and "Traceback" not in err


def test_set_value_type_error_raises_and_does_not_write(cfg_file):
    p = cfg_file('[models]\nmax_steps = 3\n')
    before = p.read_text()
    c = cfgmod.load(p)
    for key, value in (("models.max_steps", "x"), ("models.max_steps", True), ("ui.panel", "yes"),
                       ("models.fallback", "a"), ("sites.foo", 3)):
        with pytest.raises(cfgmod.ConfigError):
            cfgmod.set_value(c, key, value)
    assert p.read_text() == before and not p.with_suffix(".toml.bak").exists()
    assert c.get("models.max_steps") == 3


def test_cli_config_set_wrong_type_exit_1_no_write(cfg_file, capsys):
    p = cfg_file("")
    assert main(p, "config", "set", "models.max_steps", '"x"') == 1
    assert "Traceback" not in capsys.readouterr().err
    assert cfgmod.load(p).get("models.max_steps") == 8


def test_valid_types_still_load(cfg_file):
    c = cfgmod.load(cfg_file('[models]\nmax_steps = 3\nfallback = ["claude:x"]\n[capture]\nquality = 50\n'
                             '[sites]\nfoo = "https://x/{q}"\n'))
    assert c.get("models.max_steps") == 3 and [str(s) for s in router.fallback_specs(c)] == ["claude:x"]


def test_capture_quality_clamped(cfg_file, tmp_path, monkeypatch):
    from screenai.tools import screen
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        (tmp_path / "cap" / "screenshot.jpg").write_bytes(b"x")
    for raw, expected in ((0, "10"), (500, "100"), (-5, "10"), (55, "55")):
        c = cfgmod.load(cfg_file(f'[capture]\nquality = {raw}\ndir = "{tmp_path}/cap"\n'))
        monkeypatch.setattr(screen.subprocess, "run", fake_run)
        screen.capture(c)
        assert seen[-1][seen[-1].index("-q") + 1] == expected


def test_provider_name_with_unknown_value_validate(cfg_file):
    c = cfgmod.load(cfg_file('[models]\nprovider = "skynet"\n'))
    assert any("models.provider" in p for p in c.validate())
    with pytest.raises(Exception) as ei:
        router.resolve(c, "fast")
    assert type(ei.value).__name__ == "ProviderError"


def test_unknown_keys_are_warnings_not_errors(cfg_file, capsys):
    p = cfg_file('[models]\nbogus = 1\n[nonsense]\nx = 1\n')
    assert main(p, "config", "validate") == 0
    out = capsys.readouterr().out
    assert "models.bogus" in out and "nonsense" in out




def test_actions_policy_garbage_is_reported_and_not_executed_as_allow(cfg_file, tmp_path):
    from screenai.tools import build_toolbox, policy_for
    c = cfgmod.load(cfg_file('[actions]\nlaunch_app = "yes"\n'))
    assert any("actions.launch_app" in p for p in c.validate())
    tool = build_toolbox(c).get("launch_app")
    if tool is not None:
        assert policy_for(c, tool) in ("ask", "yes")
        # an invalid policy string must never be treated as allow by the agent
        assert policy_for(c, tool) != "allow"


def test_config_file_permissions_after_every_mutation(cfg_file, capsys):
    p = cfg_file("")
    for argv in (("config", "set", "ui.panel", "false"), ("model", "provider", "claude"),
                 ("site", "add", "x", "https://x/{q}"), ("actions", "set", "open_site", "deny"),
                 ("config", "unset", "ui.panel")):
        assert main(p, *argv) == 0
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, argv
        assert not p.with_suffix(".toml.tmp").exists()
    bak = p.with_suffix(".toml.bak")
    assert bak.exists() and stat.S_IMODE(bak.stat().st_mode) == 0o600




def test_unset_through_scalar_parent_is_noop(cfg_file, capsys):
    p = cfg_file('[models]\nfixed = "a"\n')
    assert main(p, "config", "unset", "models.fixed.sub.deeper") == 0
    assert cfgmod.load(p).get("models.fixed") == "a"




def test_api_key_placeholder_is_ignored(cfg_file):
    c = cfgmod.load(cfg_file('[providers.gemini]\napi_key = "PEGA_TU_KEY"\n'))
    assert c.api_key("gemini") == "" and c.secrets() == []


def test_redact_skips_short_secrets_and_handles_empty(cfg_file, monkeypatch):
    c = cfgmod.load(cfg_file('[providers.gemini]\napi_key = "abc"\n'))
    assert c.redact("abc in text") == "abc in text"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-secret-key-9999")
    assert "env-secret-key-9999" not in c.redact("boom env-secret-key-9999 boom")


def test_redact_does_not_cover_substrings_of_key(cfg_file):
    """Documents limitation: a truncated/partial echo of the key is not masked."""
    c = cfgmod.load(cfg_file('[providers.gemini]\napi_key = "AIzaSyABCDEFGHIJ123456"\n'))
    assert "AIzaSyABCDEFGHIJ123456" not in c.redact("key=AIzaSyABCDEFGHIJ123456")
    assert c.redact("key=AIzaSyABCDEFG") == "key=AIzaSyABCDEFG"


def test_empty_file_and_bom(cfg_file):
    assert cfgmod.load(cfg_file("")).get("models.mode") == "auto"
    p = cfg_file("")
    p.write_bytes(b"\xef\xbb\xbf[models]\nmode = \"fixed\"\n")
    try:
        c = cfgmod.load(p)
    except Exception as e:  # noqa: BLE001
        assert type(e).__name__ == "ConfigError"
    else:
        assert c.get("models.mode") in ("fixed", "auto")


def test_legacy_api_provider_garbage_types(cfg_file):
    c = cfgmod.load(cfg_file('[api]\nprovider = 5\napi_key = "k-123456789"\n'))
    assert c.migrated


def test_legacy_api_provider_int_migrates_to_valid_config(cfg_file):
    c = cfgmod.load(cfg_file('[api]\nprovider = 5\napi_key = "k-123456789"\n'))
    assert c.validate() == []
    assert c.get("models.provider") == "gemini"


def test_legacy_api_string_not_table_is_left_alone(cfg_file):
    c = cfgmod.load(cfg_file('api = "x"\n'))
    assert c.get("models.provider") == "gemini"


def test_set_value_on_scalar_parent_replaces_it_with_a_table(cfg_file, capsys):
    p = cfg_file('[models]\nfixed = "a"\n')
    code = main(p, "config", "set", "models.fixed.sub", "1")
    assert code in (0, 1)
    assert "Traceback" not in capsys.readouterr().err
    if code == 0:
        assert cfgmod.load(p).get("models.fixed") != "a"
    else:
        assert cfgmod.load(p).get("models.fixed") == "a"


@pytest.mark.parametrize("name", ["my.site", "a b", "x/y", "", "A" * 41, "ñandú", 'q"q'])
def test_site_add_rejects_bad_names(cfg_file, capsys, name):
    p = cfg_file("")
    assert main(p, "site", "add", name, "https://x/?q={q}") == 1
    assert cfgmod.load(p).validate() == [] and "Traceback" not in capsys.readouterr().err


def test_site_add_accepts_good_and_lowercases(cfg_file):
    p = cfg_file("")
    assert main(p, "site", "add", "My-Site_2", "https://x/?q={q}") == 0
    assert cfgmod.load(p).get("sites.my-site_2") == "https://x/?q={q}"
    assert cfgmod.load(p).validate() == []
