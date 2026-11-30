import pytest

from screenai import router
from screenai.agent import Agent
from screenai.errors import ProviderError
from screenai.providers.base import Media, ToolCall, ToolSpec, Turn
from screenai.tools.base import AllowAll, DenyAll, Tool, ToolOutput


def _tool(name, policy="ask", output=None, calls=None):
    def run(args, ctx):
        if calls is not None:
            calls.append(args)
        return output or ToolOutput(text=f"{name} ok")
    return Tool(spec=ToolSpec(name, name, {"type": "object", "properties": {}}), run=run,
                describe=lambda a: f"hacer {name} {a}", default_policy=policy)


def no_sleep(_s):
    pass


# ── router ──────────────────────────────────────────────────────────────────
def test_parse_spec_handles_ollama_colons():
    assert router.parse_spec("ollama:qwen3:8b", "gemini") == router.ModelSpec("ollama", "qwen3:8b")
    assert router.parse_spec("qwen3:8b", "ollama") == router.ModelSpec("ollama", "qwen3:8b")
    assert router.parse_spec("claude:claude-opus-5-5", "gemini").provider == "claude"
    with pytest.raises(ProviderError):
        router.parse_spec("", "openai")


def test_resolve_mixed_tiers(make_config):
    cfg = make_config({"models": {"provider": "ollama", "ollama": {"deep": "claude:claude-opus-5-5"}}})
    assert router.resolve(cfg, "fast") == router.ModelSpec("ollama", "qwen3:8b", "fast")
    assert router.resolve(cfg, "deep") == router.ModelSpec("claude", "claude-opus-5-5", "deep")
    assert router.can_escalate(cfg, router.resolve(cfg, "fast"))


def test_fixed_mode_disables_escalation(make_config):
    cfg = make_config({"models": {"mode": "fixed", "fixed": "claude:claude-opus-5-5"}})
    spec = router.resolve(cfg)
    assert spec == router.ModelSpec("claude", "claude-opus-5-5", "fixed")
    assert not router.can_escalate(cfg, spec)


def test_auth_error_does_not_rotate(make_config, install_fake):
    cfg = make_config({"models": {"fallback": ["claude:claude-sonnet-5-5"]}})
    gem = install_fake(cfg, "gemini", [ProviderError("auth", "API key not valid")])
    claude = install_fake(cfg, "claude", [Turn("never")])
    with pytest.raises(ProviderError) as ei:
        router.call(cfg, router.resolve(cfg), system="", messages=[], tools=[], sleep=no_sleep)
    assert ei.value.kind == "auth"
    assert len(gem.calls) == 1 and claude.calls == []


def test_rate_limit_retries_then_falls_back(make_config, install_fake):
    cfg = make_config({"models": {"fallback": ["claude:claude-sonnet-5-5"]}})
    slept = []
    gem = install_fake(cfg, "gemini", [ProviderError("rate_limit", "429"), ProviderError("unavailable", "503")])
    install_fake(cfg, "claude", [Turn("hola desde claude")])
    turn, used = router.call(cfg, router.resolve(cfg), system="", messages=[], tools=[], sleep=slept.append)
    assert turn.text == "hola desde claude" and used.provider == "claude"
    assert len(gem.calls) == 2 and slept == [router.BACKOFF_SECONDS]


# ── agent ───────────────────────────────────────────────────────────────────
def test_simple_answer_single_call(make_config, install_fake):
    cfg = make_config()
    fake = install_fake(cfg, "gemini", [Turn("Hola")])
    res = Agent(cfg, toolbox={}, sleep=no_sleep).ask("hola")
    assert res.text == "Hola" and len(fake.calls) == 1
    assert fake.calls[0]["effort"] == "low"


def test_escalation_reruns_on_deep(make_config, install_fake):
    cfg = make_config({"models": {"gemini": {"fast": "flash", "deep": "pro"}}})
    fake = install_fake(cfg, "gemini", [
        Turn("", [ToolCall("1", "escalate_to_deep", {"reason": "difícil"})]),
        Turn("respuesta profunda"),
    ])
    res = Agent(cfg, toolbox={}, sleep=no_sleep).ask("demuestra el teorema")
    assert res.escalated and res.text == "respuesta profunda"
    assert [c["model"] for c in fake.calls] == ["flash", "pro"]
    assert "escalate_to_deep" in fake.calls[0]["tools"]
    assert "escalate_to_deep" not in fake.calls[1]["tools"]
    assert fake.calls[1]["effort"] == "high"


def test_denied_confirmation_blocks_tool(make_config, install_fake):
    cfg = make_config()
    ran = []
    fake = install_fake(cfg, "gemini", [
        Turn("", [ToolCall("1", "open_site", {"site": "youtube", "query": "x"})]),
        Turn("Vale, no lo abro."),
    ])
    res = Agent(cfg, toolbox={"open_site": _tool("open_site", calls=ran)}, confirmer=DenyAll(),
                sleep=no_sleep).ask("abre youtube")
    assert ran == []
    assert res.actions[0]["status"] == "rejected"
    tool_msg = fake.calls[1]["messages"][-1]
    assert tool_msg.role == "tool" and tool_msg.tool_results[0].is_error


def test_policy_deny_never_asks(make_config, install_fake):
    cfg = make_config({"actions": {"open_site": "deny"}})

    class Boom:
        def confirm(self, *_):
            raise AssertionError("must not ask")

    install_fake(cfg, "gemini", [Turn("", [ToolCall("1", "open_site", {})]), Turn("no permitido")])
    res = Agent(cfg, toolbox={"open_site": _tool("open_site")}, confirmer=Boom(), sleep=no_sleep).ask("x")
    assert res.actions[0]["status"] == "denied_by_policy"


def test_allowed_tool_runs_and_screenshot_attached(make_config, install_fake):
    cfg = make_config()
    img = Media(b"\xff\xd8jpeg", "image/jpeg")
    fake = install_fake(cfg, "gemini", [
        Turn("", [ToolCall("1", "capture_screen", {})]),
        Turn("Veo un editor."),
    ])
    box = {"capture_screen": _tool("capture_screen", policy="allow", output=ToolOutput("ok", images=[img]))}
    res = Agent(cfg, toolbox=box, confirmer=DenyAll(), sleep=no_sleep).ask("¿qué ves?")
    assert res.text == "Veo un editor."
    second = fake.calls[1]["messages"]
    assert second[-2].role == "tool" and second[-1].role == "user" and second[-1].images == [img]


def test_vision_fallback_for_text_only_model(make_config, install_fake):
    cfg = make_config({"models": {"provider": "ollama"}})
    img = Media(b"png", "image/png")

    def describe(messages):
        assert messages[0].images == [img]
        return Turn("Una terminal con un error de Python.")

    fake = install_fake(cfg, "ollama", [
        Turn("", [ToolCall("1", "capture_screen", {})]),
        describe,
        Turn("Es un error de Python."),
    ], vision=False)
    box = {"capture_screen": _tool("capture_screen", policy="allow", output=ToolOutput("ok", images=[img]))}
    res = Agent(cfg, toolbox=box, sleep=no_sleep).ask("¿qué es esto?")
    assert res.text == "Es un error de Python."
    assert fake.calls[1]["model"] == "gemma3:4b"
    final_msgs = fake.calls[2]["messages"]
    assert "terminal con un error" in final_msgs[-1].tool_results[0].content
    assert all(not m.images for m in final_msgs)


def test_audio_native_vs_transcribed(make_config, install_fake, monkeypatch):
    cfg = make_config()
    fake = install_fake(cfg, "gemini", [Turn("ok")])
    audio = Media(b"RIFF", "audio/wav")
    Agent(cfg, toolbox={}, sleep=no_sleep).ask(audio=audio)
    assert fake.calls[0]["messages"][-1].audio == [audio]

    cfg2 = make_config({"models": {"provider": "claude"}})
    import sys
    import types
    stt = types.ModuleType("screenai.stt")
    stt.transcribe = lambda a, c: "abre youtube"
    monkeypatch.setitem(sys.modules, "screenai.stt", stt)
    fake2 = install_fake(cfg2, "claude", [Turn("ok")], audio=False)
    Agent(cfg2, toolbox={}, sleep=no_sleep).ask(audio=audio)
    last = fake2.calls[0]["messages"][-1]
    assert last.audio == [] and last.text == "abre youtube"


def test_unknown_tool_and_allow_all(make_config, install_fake):
    cfg = make_config()
    ran = []
    install_fake(cfg, "gemini", [
        Turn("", [ToolCall("1", "nope", {}), ToolCall("2", "open_site", {"q": 1})]),
        Turn("hecho"),
    ])
    res = Agent(cfg, toolbox={"open_site": _tool("open_site", calls=ran)}, confirmer=AllowAll(),
                sleep=no_sleep).ask("x")
    assert ran == [{"q": 1}] and res.text == "hecho"


def test_max_steps(make_config, install_fake):
    cfg = make_config({"models": {"max_steps": 2}})
    loop = Turn("", [ToolCall("1", "capture_screen", {})])
    install_fake(cfg, "gemini", [loop, loop])
    box = {"capture_screen": _tool("capture_screen", policy="allow")}
    res = Agent(cfg, toolbox=box, sleep=no_sleep).ask("x")
    assert "demasiados pasos" in res.text
