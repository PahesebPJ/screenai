import os
import stat

from screenai import config as cfgmod

LEGACY = """
[api]
provider = "gemini"
model    = "gemini-2.5-flash"
api_key  = "AIzaSECRETKEY123456"

[capture]
mode   = "fullscreen"
output = "/tmp/screenai/screenshot.png"

[tts]
engine = "piper"
speed  = 120

[ui]
show_notification = true
"""


def test_defaults_when_missing(tmp_path):
    cfg = cfgmod.load(tmp_path / "nope.toml")
    assert cfg.get("models.mode") == "auto"
    assert cfg.get("actions.open_site") == "ask"
    assert cfg.validate() == []


def test_legacy_migration_keeps_key_and_model(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(LEGACY)
    cfg = cfgmod.load(p)
    assert cfg.migrated
    assert cfg.api_key("gemini") == "AIzaSECRETKEY123456"
    assert cfg.get("models.gemini.fast") == "gemini-2.5-flash"
    assert cfg.get("tts.speed") == 120
    assert "mode" not in cfg.get("capture")
    assert not [w for w in cfg.warnings if w.startswith("clave desconocida")]


def test_save_is_private_and_roundtrips(tmp_path):
    p = tmp_path / "c" / "config.toml"
    raw = {"providers": {"gemini": {"api_key": "x\"y"}}, "sites": {"my site": "https://a/{q}"},
           "models": {"fallback": ["gemini:a", "claude:b"], "max_steps": 4}}
    cfgmod.save(raw, p)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    cfg = cfgmod.load(p)
    assert cfg.raw == raw


def test_unknown_keys_warn(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[models]\nmodee = "auto"\n[sites]\nanything = "https://x/{q}"\n')
    cfg = cfgmod.load(p)
    assert "clave desconocida: models.modee" in cfg.warnings
    assert not any("sites.anything" in w for w in cfg.warnings)


def test_validate_catches_bad_values(make_config):
    cfg = make_config({"models": {"mode": "fixed"}, "actions": {"open_url": "yes"},
                       "sites": {"x": "javascript:alert({q})", "y": "https://y"}})
    problems = "\n".join(cfg.validate())
    assert "models.fixed" in problems
    assert "actions.open_url" in problems
    assert "sites.x" in problems and "sites.y" in problems


def test_set_value_and_env_key(make_config, monkeypatch):
    cfg = make_config()
    cfgmod.set_value(cfg, "models.claude.fast", "claude-sonnet-5-5")
    assert cfgmod.load(cfg.path).get("models.claude.fast") == "claude-sonnet-5-5"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    assert cfg.api_key("claude") == "sk-ant-env"
    assert cfg.redact("boom sk-ant-env boom") == "boom *** boom"


def test_placeholder_key_is_ignored(make_config):
    cfg = make_config({"providers": {"gemini": {"api_key": "PEGA_TU_GEMINI_API_KEY_AQUI"}}})
    assert cfg.api_key("gemini") == ""


def test_parse_cli_value():
    assert cfgmod.parse_cli_value("true") is True
    assert cfgmod.parse_cli_value("12") == 12
    assert cfgmod.parse_cli_value('["a", "b"]') == ["a", "b"]
    assert cfgmod.parse_cli_value("gemini-3.8-flash") == "gemini-3.8-flash"
