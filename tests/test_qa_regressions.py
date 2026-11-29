"""Regression tests for review/security fixes (one test per fixed behavior)."""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tomllib
import types

import pytest
from conftest import FakeProvider

from screenai import cli, providers, router, stt, tts
from screenai import config as cfgmod
from screenai.agent import Agent
from screenai.errors import ConfigError, ProviderError
from screenai.providers.base import Media, Message, ToolCall, ToolSpec, Turn
from screenai.providers.gemini import FOREIGN_THOUGHT_SIGNATURE, GeminiProvider
from screenai.tools import memory, screen
from screenai.tools.base import AllowAll, Tool, ToolOutput

SECRET = "sk-regress-SECRET-123456789"


def mk(name, policy="allow", describe=None, run=None):
    return Tool(spec=ToolSpec(name, name, {"type": "object", "properties": {}}),
                run=run or (lambda a, c: ToolOutput(f"{name} ok")),
                describe=describe or (lambda a: f"do {name}"), default_policy=policy)


@pytest.fixture
def cfg(make_config):
    return make_config({"memory": {"enabled": False}, "models": {"gemini": {"fast": "f", "deep": "d"}}})


# -- agent / router -----------------------------------------------------------
def test_escalate_offered_on_first_step_only(cfg, install_fake):
    fake = install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("fin")])
    Agent(cfg, toolbox={"t": mk("t")}, sleep=lambda s: None).ask("x")
    assert "escalate_to_deep" in fake.calls[0]["tools"]
    assert "escalate_to_deep" not in fake.calls[1]["tools"] and "t" in fake.calls[1]["tools"]


def test_escalation_after_tool_step_is_treated_as_unknown_tool(cfg, install_fake):
    ran = []
    fake = install_fake(cfg, "gemini", [
        Turn("", [ToolCall("1", "t", {})]),
        Turn("", [ToolCall("2", "escalate_to_deep", {"reason": "r"})]),
        Turn("fin")])
    res = Agent(cfg, toolbox={"t": mk("t", run=lambda a, c: ran.append(1) or ToolOutput("ok"))},
                sleep=lambda s: None).ask("x")
    assert ran == [1] and not res.escalated and res.text == "fin" and len(fake.calls) == 3


def _two_provider_cfg(make_config, deep="ollama:qwen3:8b", fallback=None):
    return make_config({"memory": {"enabled": False},
                        "models": {"gemini": {"fast": "f", "deep": deep}, "fallback": fallback or []}})


def test_audio_transcribed_up_front_when_deep_lacks_audio(make_config, install_fake, monkeypatch):
    cfg = _two_provider_cfg(make_config)
    gem = install_fake(cfg, "gemini", [Turn("ok")], audio=True)
    install_fake(cfg, "ollama", [], audio=False)
    monkeypatch.setattr(stt, "transcribe", lambda audio, config: "hola dicho")
    Agent(cfg, toolbox={}, sleep=lambda s: None).ask("", audio=Media(b"RIFF", "audio/wav"))
    msg = gem.calls[0]["messages"][-1]
    assert msg.audio == [] and msg.text == "hola dicho"


def test_audio_transcribed_up_front_when_fallback_lacks_audio(make_config, install_fake, monkeypatch):
    cfg = _two_provider_cfg(make_config, deep="d", fallback=["ollama:qwen3:8b"])
    gem = install_fake(cfg, "gemini", [Turn("ok")], audio=True)
    install_fake(cfg, "ollama", [], audio=False)
    monkeypatch.setattr(stt, "transcribe", lambda audio, config: "oído")
    Agent(cfg, toolbox={}, sleep=lambda s: None).ask("", audio=Media(b"RIFF", "audio/wav"))
    assert gem.calls[0]["messages"][-1].audio == []


def test_audio_native_when_every_candidate_supports_it(make_config, install_fake, monkeypatch):
    cfg = _two_provider_cfg(make_config, deep="d", fallback=["claude:claude-sonnet-5-5"])
    gem = install_fake(cfg, "gemini", [Turn("ok")], audio=True)
    install_fake(cfg, "claude", [], audio=True)
    monkeypatch.setattr(stt, "transcribe", lambda *a: pytest.fail("must not transcribe"))
    Agent(cfg, toolbox={}, sleep=lambda s: None).ask("", audio=Media(b"RIFF", "audio/wav"))
    assert len(gem.calls[0]["messages"][-1].audio) == 1


def test_router_dedupes_fallback_equal_to_primary(make_config, install_fake):
    cfg = make_config({"models": {"gemini": {"fast": "f"}, "fallback": ["gemini:f", "f", "gemini:f"]}})
    gem = install_fake(cfg, "gemini", [ProviderError("unavailable", "1"), ProviderError("unavailable", "2")])
    with pytest.raises(ProviderError):
        router.call(cfg, router.resolve(cfg), system="", messages=[], tools=[], sleep=lambda s: None)
    assert len(gem.calls) == 2


def test_on_switch_not_fired_for_same_model_backoff_retry(make_config, install_fake):
    cfg = make_config({"models": {"gemini": {"fast": "f"}, "fallback": ["claude:claude-sonnet-5-5"]}})
    install_fake(cfg, "gemini", [ProviderError("rate_limit", "1"), Turn("ok after retry")])
    switches = []
    turn, _used = router.call(cfg, router.resolve(cfg), system="", messages=[], tools=[],
                             sleep=lambda s: None, on_switch=lambda s, e: switches.append(str(s)))
    assert turn.text == "ok after retry" and switches == []
    install_fake(cfg, "gemini", [ProviderError("rate_limit", "1"), ProviderError("rate_limit", "2")])
    install_fake(cfg, "claude", [Turn("c")])
    router.call(cfg, router.resolve(cfg), system="", messages=[], tools=[], sleep=lambda s: None,
                on_switch=lambda s, e: switches.append(str(s)))
    assert switches == ["claude:claude-sonnet-5-5"]


def test_ask_action_with_oversized_description_is_not_confirmable(cfg, install_fake):
    class Spy:
        calls = 0

        def confirm(self, title, detail):
            Spy.calls += 1
            return True
    ran = []
    tool = mk("big", "ask", describe=lambda a: "x" * 601, run=lambda a, c: ran.append(1) or ToolOutput("ok"))
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "big", {})]), Turn("ok")])
    res = Agent(cfg, toolbox={"big": tool}, confirmer=Spy(), sleep=lambda s: None).ask("x")
    assert Spy.calls == 0 and ran == [] and res.actions[0]["status"] == "too_long_to_confirm"


def test_description_of_exactly_600_chars_is_still_confirmable(cfg, install_fake):
    tool = mk("edge", "ask", describe=lambda a: "x" * 600)
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "edge", {})]), Turn("ok")])
    res = Agent(cfg, toolbox={"edge": tool}, confirmer=AllowAll(), sleep=lambda s: None).ask("x")
    assert res.actions[0]["status"] == "ok"


# -- config -------------------------------------------------------------------
def test_legacy_migration_seeds_fallback_minus_legacy_model(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[api]\nprovider = "gemini"\napi_key = "k-123456789"\nmodel = "gemini-3.5-flash-lite"\n')
    assert cfgmod.load(p).get("models.fallback") == ["gemini:gemini-3.5-flash"]
    p.write_text('[api]\nprovider = "gemini"\nmodel = "gemini-2.0-flash"\n')
    assert cfgmod.load(p).get("models.fallback") == ["gemini:gemini-3.5-flash-lite", "gemini:gemini-3.5-flash"]
    p.write_text('[api]\nprovider = "gemini"\n')
    assert cfgmod.load(p).get("models.fallback") == ["gemini:gemini-3.5-flash-lite", "gemini:gemini-3.5-flash"]


def test_legacy_migration_does_not_override_explicit_fallback_or_other_providers(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[api]\nprovider = "gemini"\n[models]\nfallback = ["claude:x"]\n')
    assert cfgmod.load(p).get("models.fallback") == ["claude:x"]
    p.write_text('[api]\nprovider = "claude"\n')
    assert cfgmod.load(p).get("models.fallback") == []


def test_dumps_keeps_top_level_scalars_and_roundtrips():
    data = {"version": 2, "name": "x", "models": {"mode": "auto", "gemini": {"fast": "f"}}, "flag": True}
    assert tomllib.loads(cfgmod.dumps(data)) == data


def test_config_set_refuses_dict_values_containing_api_key(tmp_path, capsys):
    p = tmp_path / "c.toml"
    cfgmod.save({}, p, backup=False)
    before = p.read_text()
    for key in ("providers.x", "providers.gemini", "providers"):
        assert cli.main(["--config", str(p), "config", "set", key, f'{{api_key="{SECRET}"}}']) == 1
    cap = capsys.readouterr()
    assert SECRET not in cap.out + cap.err and p.read_text() == before


def test_config_get_providers_masks_recursively(tmp_path, capsys):
    p = tmp_path / "c.toml"
    cfgmod.save({"providers": {"gemini": {"api_key": SECRET}, "claude": {"api_key": "short"}}}, p, backup=False)
    assert cli.main(["--config", str(p), "config", "get", "providers"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out and "short" not in out and "api_key" in out


def test_mask_recursive_unit():
    masked = cfgmod.mask("providers", {"a": {"api_key": SECRET, "host": "h"}, "b": [1]})
    assert masked["a"]["host"] == "h" and SECRET not in str(masked)


# -- runtime dir / capture / tts ----------------------------------------------
def test_runtime_dir_creates_private_dir(make_config, tmp_path):
    cfg = make_config({"capture": {"dir": str(tmp_path / "rt" / "nested")}})
    d = cfgmod.runtime_dir(cfg)
    assert d.is_dir() and (d.stat().st_mode & 0o777) == 0o700


def test_runtime_dir_tightens_loose_permissions(tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)
    cfg = cfgmod.Config(data={"capture": {"dir": str(loose)}})
    assert (cfgmod.runtime_dir(cfg).stat().st_mode & 0o777) == 0o700


def test_runtime_dir_refuses_symlink(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    cfg = cfgmod.Config(data={"capture": {"dir": str(link)}})
    with pytest.raises(ConfigError):
        cfgmod.runtime_dir(cfg)


def test_runtime_dir_default_uses_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert cfgmod.runtime_dir(cfgmod.Config(data={"capture": {"dir": ""}})) == tmp_path / "screenai"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert cfgmod.default_runtime_dir().name == f"screenai-{os.getuid()}"


def test_capture_deletes_screenshot_after_reading(make_config, tmp_path, monkeypatch):
    cfg = make_config()
    out_dir = cfgmod.runtime_dir(cfg)
    seen = {}

    def fake_grim(cmd, **kw):
        seen["path"] = cmd[-1]
        shutil.copyfile(os.devnull, cmd[-1])
        pathlib.Path(cmd[-1]).write_bytes(b"IMG")
    monkeypatch.setattr(screen.subprocess, "run", fake_grim)
    media = screen.capture(cfg)
    assert media.data == b"IMG" and not os.path.exists(seen["path"])
    assert seen["path"].startswith(str(out_dir)) and list(out_dir.glob("screenshot.*")) == []


def test_capture_failure_leaves_no_file_and_is_runtime_error(make_config, monkeypatch):
    cfg = make_config()

    def fail(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(screen.subprocess, "run", fail)
    with pytest.raises(RuntimeError):
        screen.capture(cfg)
    assert list(cfgmod.runtime_dir(cfg).glob("screenshot.*")) == []


class FakeProc:
    def __init__(self, code):
        self.pid, self.code = 424242, code

    def wait(self, timeout=None):
        return self.code


def test_tts_play_killed_by_signal_does_not_try_next_player(tmp_path, monkeypatch):
    popen_cmds = []
    monkeypatch.setattr(tts.shutil, "which", lambda c: f"/usr/bin/{c}")
    monkeypatch.setattr(tts.subprocess, "Popen", lambda cmd, **kw: popen_cmds.append(cmd[0]) or FakeProc(-15))
    with pytest.raises(tts.Stopped):
        tts._play(tmp_path / "x.wav", tmp_path)
    assert popen_cmds == ["pw-play"] and not (tmp_path / "tts.pid").exists()


def test_tts_play_nonzero_exit_falls_through_to_next_player(tmp_path, monkeypatch):
    codes = iter([1, 0])
    popen_cmds = []
    monkeypatch.setattr(tts.shutil, "which", lambda c: f"/usr/bin/{c}")
    monkeypatch.setattr(tts.subprocess, "Popen",
                        lambda cmd, **kw: popen_cmds.append(cmd[0]) or FakeProc(next(codes)))
    assert tts._play(tmp_path / "x.wav", tmp_path) is True and popen_cmds == ["pw-play", "aplay"]


def test_tts_speak_returns_true_when_interrupted_and_skips_espeak(make_config, monkeypatch):
    cfg = make_config({"tts": {"engine": "piper"}})
    monkeypatch.setattr(tts, "speak_piper", lambda *a: (_ for _ in ()).throw(tts.Stopped()))
    monkeypatch.setattr(tts, "speak_espeak", lambda *a: pytest.fail("must not fall back to espeak"))
    assert tts.speak("hola", cfg) is True


def test_tts_speak_espeak_killed_by_signal_returns_true(make_config, monkeypatch):
    cfg = make_config({"tts": {"engine": "espeak"}})
    monkeypatch.setattr(tts.shutil, "which", lambda c: f"/usr/bin/{c}")
    monkeypatch.setattr(tts.subprocess, "Popen", lambda cmd, **kw: FakeProc(-15))
    assert tts.speak("hola", cfg) is True


def test_tts_stop_ignores_stale_pid_of_unrelated_process(make_config):
    cfg = make_config()
    d = cfgmod.runtime_dir(cfg)
    victim = subprocess.Popen(["sleep", "30"])
    try:
        (d / "tts.pid").write_text(str(victim.pid))
        tts.stop(cfg)
        assert victim.poll() is None, "an unrelated process must never be signalled"
        (d / "tts.pid").write_text("not-a-pid")
        tts.stop(cfg)
        (d / "tts.pid").write_text("999999999")
        tts.stop(cfg)
    finally:
        victim.kill()
        victim.wait()


def test_tts_stop_terminates_a_real_player_by_comm(make_config, tmp_path):
    cfg = make_config()
    d = cfgmod.runtime_dir(cfg)
    player = tmp_path / "aplay"
    shutil.copy(shutil.which("sleep"), player)
    proc = subprocess.Popen([str(player), "30"])
    try:
        (d / "tts.pid").write_text(str(proc.pid))
        tts.stop(cfg)
        assert proc.wait(timeout=5) == -15
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# -- providers / stt / memory -------------------------------------------------
def test_cache_key_equal_for_reloads_and_instance_reused(tmp_path):
    p = tmp_path / "c.toml"
    cfgmod.save({"providers": {"gemini": {"api_key": SECRET}}}, p, backup=False)
    a, b = cfgmod.load(p), cfgmod.load(p)
    assert a is not b and providers.cache_key("gemini", a) == providers.cache_key("gemini", b)
    fake = FakeProvider("gemini", [])
    providers._cache[providers.cache_key("gemini", a)] = fake
    assert providers.get_provider("gemini", b) is fake
    assert SECRET not in repr(providers.cache_key("gemini", a))


def test_stt_auto_prefers_local_whisper_for_ollama(make_config, monkeypatch):
    import importlib.util
    cfg = make_config({"models": {"provider": "ollama"}, "providers": {"gemini": {"api_key": SECRET}}})
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: object() if name == "faster_whisper" else real(name, *a))
    assert stt.resolve_engine(cfg) == "whisper"
    cfg2 = make_config({"models": {"provider": "gemini"}, "providers": {"gemini": {"api_key": SECRET}}})
    assert stt.resolve_engine(cfg2) == "gemini"


def test_stt_auto_ollama_without_whisper_uses_gemini_key(make_config, monkeypatch):
    import importlib.util
    cfg = make_config({"models": {"provider": "ollama"}, "providers": {"gemini": {"api_key": SECRET}}})
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "faster_whisper" else real(name, *a))
    assert stt.resolve_engine(cfg) == "gemini"


def test_memory_clean_strips_leading_dashes():
    assert memory._clean("- --db=x") == "db=x"
    assert memory._clean("---  hola ") == "hola"
    assert memory._clean("a - b") == "a - b"


def test_memoseb_argv_ends_with_json_project_db(make_config, monkeypatch, tmp_path):
    cfg = make_config({"memory": {"project": "p", "db": str(tmp_path / "m.sqlite")}})
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return types.SimpleNamespace(stdout='{"status": "success", "payload": {}}', stderr="", returncode=0)
    monkeypatch.setattr(memory, "binary", lambda: "/usr/bin/memoseb")
    monkeypatch.setattr(memory.subprocess, "run", fake_run)
    memory.run(cfg, "recall", "--db=evil", "--limit", "3")
    assert seen["cmd"][-5:] == ["--json", "--project", "p", "--db", str(tmp_path / "m.sqlite")]
    assert seen["cmd"][:2] == ["/usr/bin/memoseb", "recall"]


def test_gemini_signature_only_on_foreign_calls():
    from google.genai import types as gt
    foreign = [Message(role="user", text="x"),
               Message(role="assistant", tool_calls=[ToolCall("toolu_1", "a", {}), ToolCall("toolu_2", "b", {})],
                       raw=[{"type": "tool_use"}], raw_provider="claude")]
    parts = GeminiProvider._contents(foreign)[1].parts
    assert all(p.thought_signature == FOREIGN_THOUGHT_SIGNATURE for p in parts)
    assert FOREIGN_THOUGHT_SIGNATURE == b"skip_thought_signature_validator"
    native = gt.Content(role="model", parts=[gt.Part(function_call=gt.FunctionCall(name="a", args={}),
                                                    thought_signature=b"real-sig")])
    replay = [Message(role="user", text="x"),
              Message(role="assistant", tool_calls=[ToolCall("gem-0", "a", {})], raw=native, raw_provider="gemini")]
    out = GeminiProvider._contents(replay)[1]
    assert out is native and out.parts[0].thought_signature == b"real-sig"
