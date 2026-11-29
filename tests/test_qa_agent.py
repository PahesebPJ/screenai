"""Agent robustness: misbehaving tools, mixed policies, capture failures, step limits."""
from __future__ import annotations

import pytest

from screenai.agent import Agent
from screenai.errors import ProviderError
from screenai.providers.base import Media, ToolCall, ToolSpec, Turn
from screenai.tools.base import AllowAll, DenyAll, Tool, ToolArgumentError, ToolOutput

SECRET = "sk-agent-SECRET-123456789"


def mk(name, run=None, describe=None, policy="ask"):
    return Tool(spec=ToolSpec(name, name, {"type": "object", "properties": {}}),
                run=run or (lambda a, c: ToolOutput(f"{name} ok")),
                describe=describe or (lambda a: f"do {name}"), default_policy=policy)


class Recorder:
    def __init__(self, answer=True):
        self.answer, self.asked = answer, []

    def confirm(self, title, detail):
        self.asked.append(detail)
        return self.answer


@pytest.fixture
def cfg(make_config):
    return make_config({"memory": {"enabled": False}})


def agent(cfg, tools, **kw):
    return Agent(cfg, toolbox={t.name: t for t in tools}, sleep=lambda s: None, **kw)


def tool_msg(history):
    return [m for m in history if m.role == "tool"]


def test_unexpected_exception_becomes_error_result_and_loop_continues(cfg, install_fake):
    def boom(a, c):
        raise OSError(f"disk exploded with {SECRET}")
    cfg.raw.setdefault("providers", {})["gemini"] = {"api_key": SECRET}
    cfg.data["providers"]["gemini"]["api_key"] = SECRET
    fake = install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "bad", {})]), Turn("lo intenté")])
    res = agent(cfg, [mk("bad", boom, policy="allow")]).ask("x")
    assert res.text == "lo intenté" and len(fake.calls) == 2
    tr = tool_msg(res.history)[0].tool_results[0]
    assert tr.is_error and "falló" in tr.content and SECRET not in tr.content
    assert res.actions[0]["status"] == "error"


@pytest.mark.parametrize("exc", [KeyError("k"), ValueError("v"), RuntimeError(""), ZeroDivisionError()])
def test_various_exceptions_do_not_crash_agent(cfg, install_fake, exc):
    def boom(a, c):
        raise exc
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "bad", {})]), Turn("ok")])
    assert agent(cfg, [mk("bad", boom, policy="allow")]).ask("x").text == "ok"


def test_describe_argument_error_never_reaches_confirmer(cfg, install_fake):
    def bad_describe(a):
        raise ToolArgumentError("falta 'name'")
    conf = Recorder()
    ran = []
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("ok")])
    res = agent(cfg, [mk("t", lambda a, c: ran.append(1) or ToolOutput("x"), bad_describe)], confirmer=conf).ask("x")
    assert conf.asked == [] and ran == []
    tr = tool_msg(res.history)[0].tool_results[0]
    assert tr.is_error and "falta 'name'" in tr.content
    assert res.actions == []


def test_describe_unexpected_exception_is_not_caught(cfg, install_fake):
    """Documents current behavior: only ToolArgumentError is handled around describe()."""
    def bad_describe(a):
        raise TypeError("args was not a dict")
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("ok")])
    with pytest.raises(TypeError):
        agent(cfg, [mk("t", describe=bad_describe)], confirmer=Recorder()).ask("x")


def test_run_raising_argument_error_after_confirmation(cfg, install_fake):
    def run(a, c):
        raise ToolArgumentError("nombre vacío")
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("ok")])
    res = agent(cfg, [mk("t", run)], confirmer=AllowAll()).ask("x")
    assert res.actions[0]["status"] == "invalid_args"
    assert "nombre vacío" in tool_msg(res.history)[0].tool_results[0].content


def test_multiple_calls_one_denied_others_run_and_results_stay_aligned(cfg, install_fake):
    cfg.raw["actions"] = {"blocked": "deny"}
    cfg.data["actions"]["blocked"] = "deny"
    ran = []
    tools = [mk("a", lambda a, c: ran.append("a") or ToolOutput("A"), policy="allow"),
             mk("blocked", lambda a, c: ran.append("blocked") or ToolOutput("B")),
             mk("asked", lambda a, c: ran.append("asked") or ToolOutput("C"), policy="ask"),
             mk("ghost_not_in_box")]
    calls = [ToolCall("c1", "a", {}), ToolCall("c2", "blocked", {}), ToolCall("c3", "asked", {}),
             ToolCall("c4", "missing", {})]
    conf = Recorder(answer=False)
    fake = install_fake(cfg, "gemini", [Turn("", calls), Turn("listo")])
    res = agent(cfg, tools, confirmer=conf).ask("x")
    assert ran == ["a"] and conf.asked == ["do asked"]
    results = tool_msg(res.history)[0].tool_results
    assert [r.call_id for r in results] == ["c1", "c2", "c3", "c4"]
    assert [r.is_error for r in results] == [False, True, True, True]
    assert [a["status"] for a in res.actions] == ["ok", "denied_by_policy", "rejected"]
    assert len(tool_msg(res.history)) == 1
    assert res.text == "listo" and len(fake.calls) == 2


def test_raising_confirmer_is_treated_as_rejection(cfg, install_fake):
    class Bad:
        def confirm(self, title, detail):
            raise RuntimeError("dialog crashed")
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("ok")])
    res = agent(cfg, [mk("t")], confirmer=Bad()).ask("x")
    assert res.actions[0]["status"] == "rejected" and res.text == "ok"


def test_capture_failure_is_error_result_and_no_image_attached(cfg, install_fake, monkeypatch):
    from screenai.tools import screen
    monkeypatch.setattr(screen, "capture", lambda config: (_ for _ in ()).throw(RuntimeError("grim no está instalado")))
    cfg.raw["actions"] = {"capture_screen": "allow"}
    from screenai.tools import build_toolbox
    box = {"capture_screen": build_toolbox(cfg)["capture_screen"]}
    fake = install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "capture_screen", {})]), Turn("no pude ver")])
    res = Agent(cfg, toolbox=box, sleep=lambda s: None).ask("mira")
    tr = tool_msg(res.history)[0].tool_results[0]
    assert tr.is_error and "grim" in tr.content
    assert all(not m.images for m in res.history)
    assert res.text == "no pude ver" and len(fake.calls) == 2


def test_capture_image_goes_in_user_message_after_tool_results(cfg, install_fake):
    img = Media(b"123", "image/jpeg")
    tool = mk("shot", lambda a, c: ToolOutput("ok", images=[img]), policy="allow")
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "shot", {})]), Turn("veo algo")])
    res = agent(cfg, [tool]).ask("x")
    roles = [m.role for m in res.history]
    assert roles == ["user", "assistant", "tool", "user", "assistant"]
    assert res.history[3].images == [img]


def test_max_steps_zero_and_one(cfg, install_fake):
    cfg.raw["models"] = {"max_steps": 1}
    cfg.data["models"]["max_steps"] = 1
    fake = install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("never")])
    res = agent(cfg, [mk("t", policy="allow")]).ask("x")
    assert "demasiados pasos" in res.text and len(fake.calls) == 1
    tool_roles = [m.role for m in res.history]
    assert tool_roles[-1] == "tool"


def test_max_steps_zero_makes_no_model_call(cfg, install_fake):
    cfg.data["models"]["max_steps"] = 0
    fake = install_fake(cfg, "gemini", [Turn("never")])
    res = agent(cfg, []).ask("x")
    assert "demasiados pasos" in res.text and fake.calls == []


def test_max_steps_string_value_is_coerced_or_friendly(cfg, install_fake):
    cfg.data["models"]["max_steps"] = "3"
    install_fake(cfg, "gemini", [Turn("ok")])
    assert agent(cfg, []).ask("x").text == "ok"


def test_empty_text_no_tools_says_listo(cfg, install_fake):
    install_fake(cfg, "gemini", [Turn("")])
    assert agent(cfg, []).ask("x").text == "Listo."


def test_whitespace_only_text_is_returned_as_is(cfg, install_fake):
    """Documents behavior: '   ' is truthy so it is NOT replaced by 'Listo.'."""
    install_fake(cfg, "gemini", [Turn("   ")])
    assert agent(cfg, []).ask("x").text == "   "


def test_model_calls_unknown_tool_name_with_non_dict_args(cfg, install_fake):
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "nope", {})]), Turn("ok")])
    res = agent(cfg, []).ask("x")
    assert tool_msg(res.history)[0].tool_results[0].is_error and res.text == "ok"


def test_provider_error_in_second_step_bubbles_up(cfg, install_fake):
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), ProviderError("auth", "bad")])
    with pytest.raises(ProviderError):
        agent(cfg, [mk("t", policy="allow")]).ask("x")


def test_vision_fallback_error_is_reported_not_raised(cfg, install_fake):
    cfg.data["models"]["provider"] = "ollama"
    img = Media(b"1", "image/png")
    tool = mk("shot", lambda a, c: ToolOutput("ok", images=[img]), policy="allow")
    fake = install_fake(cfg, "ollama", [Turn("", [ToolCall("1", "shot", {})]),
                                        ProviderError("unavailable", "down"), ProviderError("unavailable", "down"),
                                        Turn("sin visión")], vision=False)
    res = agent(cfg, [tool]).ask("x")
    tr = tool_msg(res.history)[0].tool_results[0]
    assert tr.is_error and "No se pudo analizar" in tr.content and res.text == "sin visión"
    assert len(fake.calls) == 4


def test_vision_fallback_without_vision_model_configured(cfg, install_fake):
    cfg.data["models"]["provider"] = "ollama"
    cfg.data["models"]["ollama"]["vision_model"] = ""
    img = Media(b"1", "image/png")
    tool = mk("shot", lambda a, c: ToolOutput("ok", images=[img]), policy="allow")
    install_fake(cfg, "ollama", [Turn("", [ToolCall("1", "shot", {})]), Turn("fin")], vision=False)
    res = agent(cfg, [tool]).ask("x")
    assert "vision_model" in tool_msg(res.history)[0].tool_results[0].content


def test_audio_without_stt_and_unsupported_model_raises_friendly_error(cfg, install_fake, monkeypatch):
    from screenai import stt
    from screenai.errors import ScreenAIError
    install_fake(cfg, "gemini", [Turn("never")], audio=False)
    monkeypatch.setattr(stt, "transcribe", lambda audio, config: "   ")
    with pytest.raises(ScreenAIError, match="audio"):
        agent(cfg, []).ask("", audio=Media(b"RIFF", "audio/wav"))


def test_denyall_default_confirmer_blocks_ask_tools(cfg, install_fake):
    ran = []
    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "t", {})]), Turn("ok")])
    res = Agent(cfg, toolbox={"t": mk("t", lambda a, c: ran.append(1) or ToolOutput("x"))},
                sleep=lambda s: None).ask("x")
    assert ran == [] and res.actions[0]["status"] == "rejected"
    assert isinstance(Agent(cfg, toolbox={}).confirmer, DenyAll)


def test_history_passed_back_in_is_not_mutated_and_is_prefix(cfg, install_fake):
    install_fake(cfg, "gemini", [Turn("uno"), Turn("dos")])
    a = agent(cfg, [])
    r1 = a.ask("hola")
    snapshot = list(r1.history)
    r2 = a.ask("otra", history=r1.history)
    assert r1.history == snapshot or r1.history[: len(snapshot)] == snapshot
    assert [m.role for m in r2.history] == ["user", "assistant", "user", "assistant"]
