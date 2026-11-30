"""Cross-provider history: a conversation started on one provider must stay valid on another."""
from __future__ import annotations

import itertools
import json

import pytest

from screenai import providers
from screenai.agent import Agent
from screenai.errors import ProviderError
from screenai.providers.base import Media, Message, ToolCall, ToolResult, ToolSpec, Turn
from screenai.providers.claude import ClaudeProvider
from screenai.providers.gemini import GeminiProvider
from screenai.providers.ollama import OllamaProvider
from screenai.providers.openai import OpenAIProvider
from screenai.tools.base import AllowAll, Tool, ToolOutput


def _tool(name="launch_app", policy="allow"):
    return Tool(spec=ToolSpec(name, name, {"type": "object", "properties": {}}),
                run=lambda a, c: ToolOutput(text=f"{name} ok"), describe=lambda a: name, default_policy=policy)


def gemini_history(turns: int = 2, parallel: int = 2) -> list[Message]:
    """User ask + `turns` rounds of `parallel` tool calls with Gemini-style ids (gem-0, gem-1 repeat per turn)."""
    msgs = [Message(role="user", text="haz cosas")]
    for t in range(turns):
        calls = [ToolCall(f"gem-{i}", "launch_app", {"name": f"app{t}{i}"}) for i in range(parallel)]
        msgs.append(Message(role="assistant", text="", tool_calls=calls, raw="<gemini native>", raw_provider="gemini"))
        msgs.append(Message(role="tool", tool_results=[
            ToolResult(c.id, c.name, f"res {c.arguments['name']}") for c in calls]))
    msgs.append(Message(role="assistant", text="hecho", raw="<gemini native>", raw_provider="gemini"))
    msgs.append(Message(role="user", text="otra cosa"))
    return msgs


def check_claude_structure(out: list[dict]) -> None:
    assert out and out[0]["role"] == "user"
    seen_use_ids: set[str] = set()
    for prev, cur in itertools.pairwise(out):
        assert prev["role"] != cur["role"], "roles must alternate"
    for idx, m in enumerate(out):
        assert m["content"], "no empty content"
        for b in m["content"]:
            if b["type"] == "tool_use":
                assert b["id"] not in seen_use_ids, f"duplicate tool_use id {b['id']}"
                seen_use_ids.add(b["id"])
        uses = [b["id"] for b in m["content"] if b["type"] == "tool_use"]
        if uses:
            assert m["role"] == "assistant" and idx + 1 < len(out)
            nxt = out[idx + 1]
            results = [b["tool_use_id"] for b in nxt["content"] if b["type"] == "tool_result"]
            assert sorted(results) == sorted(uses), "every tool_use needs exactly one tool_result next"
            assert nxt["content"][0]["type"] == "tool_result", "tool_result blocks must come first"
    all_results = [b["tool_use_id"] for m in out for b in m["content"] if b["type"] == "tool_result"]
    assert set(all_results) <= seen_use_ids


def test_claude_converts_gemini_history_with_repeating_ids(make_config):
    cfg = make_config()
    out = ClaudeProvider(cfg)._convert(gemini_history(turns=3, parallel=2))
    check_claude_structure(out)
    json.dumps(out)


def test_claude_empty_and_duplicate_ids_get_unique_tool_use_ids(make_config):
    cfg = make_config()
    calls = [ToolCall("", "a", {}), ToolCall("", "b", {}), ToolCall("same", "c", {}), ToolCall("same", "d", {})]
    msgs = [Message(role="user", text="x"),
            Message(role="assistant", tool_calls=calls, raw_provider="gemini", raw="x"),
            Message(role="tool", tool_results=[ToolResult(c.id, c.name, f"r-{c.name}") for c in calls])]
    out = ClaudeProvider(cfg)._convert(msgs)
    uses = [b["id"] for b in out[1]["content"]]
    assert len(set(uses)) == 4


def test_claude_same_raw_id_results_map_one_to_one(make_config):
    cfg = make_config()
    calls = [ToolCall("same", "c", {}), ToolCall("same", "d", {})]
    msgs = [Message(role="user", text="x"),
            Message(role="assistant", tool_calls=calls, raw_provider="gemini", raw="x"),
            Message(role="tool", tool_results=[ToolResult("same", "c", "rc"), ToolResult("same", "d", "rd")])]
    check_claude_structure(ClaudeProvider(cfg)._convert(msgs))


def test_claude_tool_call_without_result_is_not_silently_valid(make_config):
    """Documents behavior: an orphan assistant tool_use (result lost) yields invalid structure for Claude."""
    cfg = make_config()
    msgs = [Message(role="user", text="x"),
            Message(role="assistant", tool_calls=[ToolCall("gem-0", "a", {})], raw_provider="gemini", raw="x"),
            Message(role="user", text="siguiente")]
    out = ClaudeProvider(cfg)._convert(msgs)
    with pytest.raises(AssertionError):
        check_claude_structure(out)


def test_claude_screenshot_after_tool_results_merges_into_same_user_turn(make_config):
    cfg = make_config()
    img = Media(b"\xff\xd8x", "image/jpeg")
    msgs = [Message(role="user", text="mira"),
            Message(role="assistant", tool_calls=[ToolCall("gem-0", "capture_screen", {})], raw_provider="gemini"),
            Message(role="tool", tool_results=[ToolResult("gem-0", "capture_screen", "ok")]),
            Message(role="user", text="Captura de pantalla actual.", images=[img])]
    out = ClaudeProvider(cfg)._convert(msgs)
    check_claude_structure(out)
    assert out[2]["content"][0]["type"] == "tool_result" and out[2]["content"][-1]["type"] == "text"


def test_claude_replays_own_raw_but_not_foreign_raw(make_config):
    cfg = make_config()
    own = [{"type": "thinking", "thinking": "hmm", "signature": "s"},
           {"type": "tool_use", "id": "toolu_1", "name": "a", "input": {}}]
    msgs = [Message(role="user", text="x"),
            Message(role="assistant", tool_calls=[ToolCall("toolu_1", "a", {})], raw=own, raw_provider="claude"),
            Message(role="tool", tool_results=[ToolResult("toolu_1", "a", "r")])]
    out = ClaudeProvider(cfg)._convert(msgs)
    assert out[1]["content"][0]["type"] == "thinking"
    check_claude_structure(out)


def test_all_adapters_convert_the_same_foreign_history(make_config):
    cfg = make_config()
    hist = gemini_history()
    check_claude_structure(ClaudeProvider(cfg)._convert(hist))
    oai = OpenAIProvider._messages("sys", hist)
    ollama = OllamaProvider._messages("sys", hist)
    json.dumps(oai)
    json.dumps(ollama)
    pending: set[str] = set()
    for m in oai:
        if m["role"] == "assistant" and m.get("tool_calls"):
            pending = {c["id"] for c in m["tool_calls"]}
        if m["role"] == "tool":
            assert m["tool_call_id"] in pending
            pending.discard(m["tool_call_id"])
    assert any(m["role"] == "tool" for m in ollama)


def test_gemini_converts_claude_and_ollama_history(make_config):
    ids = ["toolu_01ABC", "ollama-3", "call_0", ""]
    for cid in ids:
        msgs = [Message(role="user", text="x"),
                Message(role="assistant", tool_calls=[ToolCall(cid, "launch_app", {"name": "a"})],
                        raw=[{"type": "tool_use"}], raw_provider="claude"),
                Message(role="tool", tool_results=[ToolResult(cid, "launch_app", "ok"),]),
                Message(role="assistant", text="listo", raw_provider="claude", raw=[{"type": "text"}])]
        contents = GeminiProvider._contents(msgs)
        assert [c.role for c in contents] == ["user", "model", "user", "model"]
        assert contents[1].parts[0].function_call.name == "launch_app"
        assert contents[2].parts[0].function_response.name == "launch_app"


def test_gemini_replays_gemini_raw_only(make_config):
    sentinel = object()
    msgs = [Message(role="user", text="x"), Message(role="assistant", text="t", raw=sentinel, raw_provider="gemini"),
            Message(role="assistant", text="t2", raw=sentinel, raw_provider="claude")]
    contents = GeminiProvider._contents(msgs)
    assert contents[1] is sentinel and contents[2] is not sentinel


# -- agent-level, end to end with the scripted providers ----------------------
def test_escalation_from_ollama_fast_to_claude_deep(make_config, install_fake):
    cfg = make_config({"memory": {"enabled": False},
                       "models": {"provider": "ollama", "ollama": {"fast": "qwen3:8b", "deep": "claude:claude-opus-5-5"}}})
    ollama = install_fake(cfg, "ollama", [Turn("", [ToolCall("ollama-0", "escalate_to_deep", {"reason": "dificil"})])])
    seen = {}

    def deep(messages):
        seen["claude"] = ClaudeProvider(cfg)._convert(messages)
        return Turn("respuesta profunda")
    claude = install_fake(cfg, "claude", [deep])
    res = Agent(cfg, toolbox={}, sleep=lambda s: None).ask("pregunta difícil")
    assert res.escalated and res.text == "respuesta profunda" and str(res.spec) == "claude:claude-opus-5-5"
    assert len(ollama.calls) == 1 and len(claude.calls) == 1
    assert "escalate_to_deep" not in claude.calls[0]["tools"]
    assert claude.calls[0]["effort"] == "high"
    # escalation turn must not leak into the deep model's history
    assert [m.role for m in claude.calls[0]["messages"]] == ["user"]
    check_claude_structure(seen["claude"])


def test_escalation_alongside_other_tool_call_drops_those_calls(make_config, install_fake):
    cfg = make_config({"memory": {"enabled": False}, "models": {"gemini": {"fast": "f", "deep": "d"}}})
    ran = []
    tool = Tool(spec=ToolSpec("launch_app", "x", {"type": "object", "properties": {}}),
                run=lambda a, c: ran.append(a) or ToolOutput("ok"), describe=lambda a: "x", default_policy="allow")
    install_fake(cfg, "gemini", [Turn("", [ToolCall("gem-0", "launch_app", {}),
                                           ToolCall("gem-1", "escalate_to_deep", {"reason": "r"})]),
                                 Turn("deep answer")])
    res = Agent(cfg, toolbox={"launch_app": tool}, sleep=lambda s: None).ask("x")
    assert res.escalated and res.text == "deep answer" and ran == []


def test_fallback_gemini_to_claude_mid_loop_with_gemini_tool_history(make_config, install_fake):
    cfg = make_config({"memory": {"enabled": False},
                       "models": {"fallback": ["claude:claude-sonnet-5-5"], "gemini": {"fast": "f", "deep": "f"}}})
    gem = install_fake(cfg, "gemini", [
        Turn("", [ToolCall("gem-0", "launch_app", {"name": "a"}), ToolCall("gem-1", "launch_app", {"name": "b"})],
             raw="<gemini content>"),
        Turn("", [ToolCall("gem-0", "launch_app", {"name": "c"})], raw="<gemini content 2>"),
        ProviderError("unavailable", "503"), ProviderError("unavailable", "503"),
    ])
    converted = {}

    def claude_turn(messages):
        converted["out"] = ClaudeProvider(cfg)._convert(messages)
        return Turn("fin desde claude")
    install_fake(cfg, "claude", [claude_turn])
    switches = []
    res = Agent(
        cfg, toolbox={"launch_app": _tool()}, confirmer=AllowAll(), sleep=lambda s: None,
        on_event=lambda k, d: switches.append(k) if k == "switch" else None).ask("hazlo")
    assert res.text == "fin desde claude" and str(res.spec) == "claude:claude-sonnet-5-5"
    assert len(gem.calls) == 4 and switches == ["switch"]
    check_claude_structure(converted["out"])
    assert sum(b["type"] == "tool_use" for m in converted["out"] for b in m["content"]) == 3


def test_fallback_claude_back_to_gemini_history_is_convertible(make_config):
    """claude native raw blocks in history must be ignored by gemini/openai/ollama converters."""
    own = [{"type": "tool_use", "id": "toolu_9", "name": "a", "input": {"x": 1}}]
    hist = [Message(role="user", text="x"),
            Message(role="assistant", tool_calls=[ToolCall("toolu_9", "a", {"x": 1})], raw=own, raw_provider="claude"),
            Message(role="tool", tool_results=[ToolResult("toolu_9", "a", "r", is_error=True)])]
    assert GeminiProvider._contents(hist)[2].parts[0].function_response.response == {"error": "r"}
    assert OpenAIProvider._messages("", hist)[2]["content"] == "Error: r"
    assert OllamaProvider._messages("", hist)[2]["content"] == "Error: r"


def test_provider_cache_key_depends_on_settings_not_identity(make_config):
    a = make_config()
    b = make_config()
    c = make_config({"providers": {"gemini": {"api_key": "other-key-123456"}}})
    assert providers.cache_key("gemini", a) == providers.cache_key("gemini", b)
    assert providers.cache_key("gemini", a) != providers.cache_key("gemini", c)
    assert "other-key-123456" not in str(providers.cache_key("gemini", c))
