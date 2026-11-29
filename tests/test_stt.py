from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import types

import pytest

from screenai import config as cfgmod
from screenai import stt
from screenai.errors import ScreenAIError
from screenai.providers.base import Media

AUDIO = Media(data=b"RIFFdata", mime="audio/wav")


@pytest.fixture(autouse=True)
def reset_whisper_cache():
    stt._WHISPER_MODELS.clear()
    yield
    stt._WHISPER_MODELS.clear()


def whisper_installed(monkeypatch, installed: bool):
    real = importlib.util.find_spec
    monkeypatch.setattr(stt.importlib.util, "find_spec",
                        lambda name, *a: (object() if installed else None) if name == "faster_whisper"
                        else real(name, *a))


def test_auto_prefers_gemini_then_openai_then_whisper(make_config, monkeypatch):
    whisper_installed(monkeypatch, True)
    both = make_config({"providers": {"gemini": {"api_key": "g" * 10}, "openai": {"api_key": "o" * 10}}})
    assert stt.resolve_engine(both) == "gemini"
    openai_only = make_config({"providers": {"openai": {"api_key": "o" * 10}}})
    assert stt.resolve_engine(openai_only) == "openai"
    assert stt.resolve_engine(make_config()) == "whisper"


def test_auto_skips_openai_with_custom_base_url(make_config, monkeypatch):
    whisper_installed(monkeypatch, True)
    cfg = make_config({"providers": {"openai": {"api_key": "o" * 10, "base_url": "http://localhost:1234/v1"}}})
    assert stt.resolve_engine(cfg) == "whisper"


def test_auto_without_any_engine_raises_with_hint(make_config, monkeypatch):
    whisper_installed(monkeypatch, False)
    with pytest.raises(ScreenAIError, match="enable-whisper"):
        stt.resolve_engine(make_config())


def test_auto_uses_env_keys(make_config, monkeypatch):
    whisper_installed(monkeypatch, False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-123456")
    assert stt.resolve_engine(make_config()) == "openai"


def test_explicit_engine_wins_over_keys(make_config):
    cfg = make_config({"stt": {"engine": "whisper"}, "providers": {"gemini": {"api_key": "g" * 10}}})
    assert stt.resolve_engine(cfg) == "whisper"


def test_gemini_engine_uses_model_fallback_and_strips_prefix(make_config, monkeypatch):
    calls = []
    from screenai.providers import gemini

    monkeypatch.setattr(gemini.GeminiProvider, "transcribe",
                        lambda self, audio, mime, model: calls.append((audio, mime, model)) or "hola")
    cfg = make_config({"stt": {"engine": "gemini"}, "models": {"gemini": {"fast": "gemini:flash-x"}}})
    assert stt.transcribe(AUDIO, cfg) == "hola"
    assert calls == [(b"RIFFdata", "audio/wav", "flash-x")]
    cfg2 = make_config({"stt": {"engine": "gemini", "gemini_model": "custom"}})
    stt.transcribe(AUDIO, cfg2)
    assert calls[-1][2] == "custom"


def test_openai_engine_default_and_custom_model(make_config, monkeypatch):
    calls = []
    from screenai.providers import openai as oa

    monkeypatch.setattr(oa.OpenAIProvider, "transcribe",
                        lambda self, audio, mime, model: calls.append(model) or "hola")
    assert stt.transcribe(AUDIO, make_config({"stt": {"engine": "openai"}})) == "hola"
    stt.transcribe(AUDIO, make_config({"stt": {"engine": "openai", "openai_model": "gpt-4o-transcribe"}}))
    assert calls == ["whisper-1", "gpt-4o-transcribe"]


def test_whisper_engine_loads_once_and_transcribes(make_config, monkeypatch):
    loaded = []
    seen_paths = []

    class FakeModel:
        def __init__(self, name, device, compute_type):
            loaded.append((name, device, compute_type))

        def transcribe(self, path, language):
            with open(path, "rb") as f:
                seen_paths.append((path, f.read(), language))
            return iter([types.SimpleNamespace(text=" hola "), types.SimpleNamespace(text="mundo")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    cfg = make_config({"stt": {"engine": "whisper"}})
    assert stt.transcribe(AUDIO, cfg) == "hola mundo"
    stt.transcribe(AUDIO, cfg)
    assert loaded == [("small", "auto", "int8")]
    assert seen_paths[0][1:] == (b"RIFFdata", "es")
    import os
    assert not os.path.exists(seen_paths[0][0])


def test_whisper_missing_package_gives_hint(make_config, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(ScreenAIError, match="enable-whisper"):
        stt.transcribe(AUDIO, make_config({"stt": {"engine": "whisper"}}))


# ── CLI ──────────────────────────────────────────────────────────────────────
def parse(argv, config_path):
    root = argparse.ArgumentParser(prog="screenai")
    root.add_argument("--config")
    stt.register(root.add_subparsers(dest="command"))
    return root.parse_args(["--config", str(config_path), *argv])


def test_cli_set_persists_and_validates(make_config, capsys):
    cfg = make_config()
    args = parse(["stt", "set", "openai"], cfg.path)
    assert args.func(args) == 0
    assert cfgmod.load(cfg.path).get("stt.engine") == "openai"
    bad = parse(["stt", "set", "nonsense"], cfg.path)
    assert bad.func(bad) == 1
    assert cfgmod.load(cfg.path).get("stt.engine") == "openai"
    assert "inválido" in capsys.readouterr().err


def test_cli_show_reports_resolution(make_config, monkeypatch, capsys):
    whisper_installed(monkeypatch, False)
    cfg = make_config({"providers": {"gemini": {"api_key": "g" * 10}}})
    args = parse(["stt", "show"], cfg.path)
    assert args.func(args) == 0
    out = capsys.readouterr().out
    assert "configurado: auto" in out and "activo: gemini (auto)" in out
    empty = make_config({"providers": {"gemini": {"api_key": ""}}})
    args = parse(["stt"], empty.path)
    assert args.func(args) == 0
    assert "ninguno" in capsys.readouterr().out


def test_cli_enable_whisper_confirms_installs_and_sets(make_config, monkeypatch, capsys):
    cfg = make_config()
    runs = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: runs.append((cmd, check))
                        or subprocess.CompletedProcess(cmd, 0))
    answers = iter(["n", "s"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    declined = parse(["stt", "enable-whisper"], cfg.path)
    assert declined.func(declined) == 1 and runs == []
    assert "500 MB" in capsys.readouterr().out
    assert cfgmod.load(cfg.path).get("stt.engine") == "auto"

    accepted = parse(["stt", "enable-whisper"], cfg.path)
    assert accepted.func(accepted) == 0
    assert runs == [([sys.executable, "-P", "-m", "pip", "install", "faster-whisper"], False)]
    assert cfgmod.load(cfg.path).get("stt.engine") == "whisper"


def test_cli_enable_whisper_yes_skips_prompt_and_failed_install_keeps_engine(make_config, monkeypatch):
    cfg = make_config()
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: subprocess.CompletedProcess(cmd, 3))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("must not prompt with --yes"))
    args = parse(["stt", "enable-whisper", "--yes"], cfg.path)
    assert args.func(args) == 3
    assert cfgmod.load(cfg.path).get("stt.engine") == "auto"
