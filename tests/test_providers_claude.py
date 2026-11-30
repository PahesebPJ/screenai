from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types import Message as ApiMessage
from anthropic.types import TextBlock, ThinkingBlock, ToolUseBlock

from screenai.errors import ProviderError
from screenai.providers.base import Media, Message, ToolCall, ToolResult, ToolSpec
from screenai.providers.claude import FALLBACK_BETA, ClaudeProvider, sanitize_id

KEY = "sk-ant-secret-key-123456"


def api_error(cls, status: int, message: str = "boom"):
    req = httpx2.Request("POST", "http://test")
    return cls(message, response=httpx2.Response(status, request=req), body=None)


def make_response(content, stop_reason="end_turn", stop_details=None):
    return ApiMessage.model_construct(
        id="msg_1", type="message", role="assistant", model="claude-sonnet-5-5", content=content,
        stop_reason=stop_reason, stop_details=stop_details, stop_sequence=None,
        usage=SimpleNamespace(input_tokens=1, output_tokens=1))


class FakeEndpoint:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


class FakeClient:
    def __init__(self, plain=(), beta=()):
        self.messages = FakeEndpoint(plain)
        self.beta = SimpleNamespace(messages=FakeEndpoint(beta))
        self.models = SimpleNamespace(list=lambda: [SimpleNamespace(id="claude-b"), SimpleNamespace(id="claude-a")])


@pytest.fixture
def provider(make_config):
    def _make(fallback: bool = False, plain=(), beta=()):
        cfg = make_config({"providers": {"claude": {"api_key": KEY, "refusal_fallback": fallback}}})
        p = ClaudeProvider(cfg)
        p._client = FakeClient(plain, beta)
        return p
    return _make


TEXT = make_response([TextBlock(type="text", text=" hola ")])
SPEC = ToolSpec("capture_screen", "Capture", {"type": "object", "properties": {}})


def chat(p, messages=None, **kw):
    return p.chat(model="claude-sonnet-5-5", system=kw.pop("system", "sys"),
                  messages=messages or [Message(role="user", text="hi")], tools=kw.pop("tools", []), **kw)


def test_request_shape(provider):
    p = provider(plain=[TEXT])
    turn = chat(p, tools=[SPEC], effort="high")
    sent = p._client.messages.calls[0]
    assert sent["max_tokens"] == 16000
    assert sent["output_config"] == {"effort": "high"}
    assert sent["system"] == "sys"
    assert sent["tools"] == [{"name": "capture_screen", "description": "Capture",
                              "input_schema": {"type": "object", "properties": {}}}]
    for forbidden in ("thinking", "tool_choice", "temperature"):
        assert forbidden not in sent
    assert sent["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    assert turn.text == "hola" and turn.tool_calls == []


def test_no_system_no_tools_omitted(provider):
    p = provider(plain=[TEXT])
    chat(p, system="")
    sent = p._client.messages.calls[0]
    assert "system" not in sent and "tools" not in sent


def test_tool_use_parsed_and_raw_kept(provider):
    blocks = [ThinkingBlock(type="thinking", thinking="hmm", signature="sig"),
              ToolUseBlock(type="tool_use", id="toolu_1", name="capture_screen", input={"a": 1})]
    p = provider(plain=[make_response(blocks, "tool_use")])
    turn = chat(p, tools=[SPEC])
    assert turn.tool_calls == [ToolCall(id="toolu_1", name="capture_screen", arguments={"a": 1})]
    assert turn.raw == blocks and turn.model == "claude-sonnet-5-5"


def test_tool_round_trip_and_image_merge(provider):
    p = provider(plain=[TEXT])
    img = Media(data=b"\x89PNG", mime="image/png")
    msgs = [
        Message(role="user", text="mira"),
        Message(role="assistant", text="voy", tool_calls=[ToolCall("t1", "capture_screen", {"x": 1}),
                                                          ToolCall("t2", "other", {})]),
        Message(role="tool", tool_results=[ToolResult("t1", "capture_screen", "ok"),
                                           ToolResult("t2", "other", "fallo", is_error=True)]),
        Message(role="user", text="captura", images=[img]),
    ]
    chat(p, msgs)
    sent = p._client.messages.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[1]["content"] == [
        {"type": "text", "text": "voy"},
        {"type": "tool_use", "id": "t1", "name": "capture_screen", "input": {"x": 1}},
        {"type": "tool_use", "id": "t2", "name": "other", "input": {}},
    ]
    merged = sent[2]["content"]
    assert [b["type"] for b in merged] == ["tool_result", "tool_result", "image", "text"]
    assert merged[0] == {"type": "tool_result", "tool_use_id": "t1", "content": "ok", "is_error": False}
    assert merged[1]["is_error"] is True
    assert merged[2]["source"]["type"] == "base64" and merged[2]["source"]["media_type"] == "image/png"


def test_raw_replayed_only_for_claude(provider):
    raw = [ThinkingBlock(type="thinking", thinking="hmm", signature="sig"),
           TextBlock(type="text", text="native"),
           ToolUseBlock(type="tool_use", id="toolu_1", name="capture_screen", input={})]
    claude_msg = Message(role="assistant", text="plain", raw=raw, raw_provider="claude",
                         tool_calls=[ToolCall("toolu_1", "capture_screen", {})])
    foreign = Message(role="assistant", text="plain", raw=["gemini-content"], raw_provider="gemini")
    p = provider(plain=[TEXT, TEXT])
    results = Message(role="tool", tool_results=[ToolResult("toolu_1", "capture_screen", "ok")])
    chat(p, [Message(role="user", text="a"), claude_msg, results])
    chat(p, [Message(role="user", text="a"), foreign, Message(role="user", text="b")])
    replayed = p._client.messages.calls[0]["messages"][1]["content"]
    assert [b["type"] for b in replayed] == ["thinking", "text", "tool_use"]
    assert replayed[0]["signature"] == "sig" and replayed[1]["text"] == "native"
    assert p._client.messages.calls[1]["messages"][1]["content"] == [{"type": "text", "text": "plain"}]


def test_sanitize_ids_consistent_between_use_and_result(provider):
    assert sanitize_id("toolu_01-A") == "toolu_01-A"
    odd = "call.1:x"
    clean = sanitize_id(odd)
    assert clean == sanitize_id(odd) and clean.replace("_", "").replace("-", "").isalnum()
    p = provider(plain=[TEXT])
    msgs = [Message(role="user", text="a"),
            Message(role="assistant", tool_calls=[ToolCall(odd, "capture_screen", {})]),
            Message(role="tool", tool_results=[ToolResult(odd, "capture_screen", "ok")])]
    chat(p, msgs)
    sent = p._client.messages.calls[0]["messages"]
    assert sent[1]["content"][0]["id"] == clean
    assert sent[2]["content"][0]["tool_use_id"] == clean


def test_duplicate_ids_across_turns_are_made_unique(provider):
    p = provider(plain=[TEXT])
    msgs = [Message(role="user", text="a"),
            Message(role="assistant", tool_calls=[ToolCall("gem-0", "x", {})]),
            Message(role="tool", tool_results=[ToolResult("gem-0", "x", "1")]),
            Message(role="assistant", tool_calls=[ToolCall("gem-0", "x", {})]),
            Message(role="tool", tool_results=[ToolResult("gem-0", "x", "2")])]
    chat(p, msgs)
    sent = p._client.messages.calls[0]["messages"]
    ids = [sent[1]["content"][0]["id"], sent[3]["content"][0]["id"]]
    assert ids[0] != ids[1]
    assert sent[2]["content"][0]["tool_use_id"] == ids[0] and sent[4]["content"][0]["tool_use_id"] == ids[1]


def test_refusal_raises_with_category(provider):
    refused = make_response([], "refusal", SimpleNamespace(category="cyber", explanation=None))
    p = provider(plain=[refused])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == "bad_request" and not ei.value.retryable
    assert str(ei.value) == "Claude rechazó la petición (cyber)"


def test_refusal_fallback_uses_beta_client(provider):
    p = provider(fallback=True, beta=[TEXT])
    assert chat(p).text == "hola"
    call = p._client.beta.messages.calls[0]
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert p._client.messages.calls == []


def test_refusal_fallback_degrades_once_and_remembers(provider):
    rejected = api_error(anthropic.BadRequestError, 400,
                         "Unexpected value(s) `server-side-fallback` for the `anthropic-beta` header")
    p = provider(fallback=True, beta=[rejected], plain=[TEXT, TEXT])
    assert chat(p).text == "hola"
    assert chat(p).text == "hola"
    assert len(p._client.beta.messages.calls) == 1
    assert len(p._client.messages.calls) == 2


def test_unrelated_bad_request_with_fallback_is_not_swallowed(provider):
    p = provider(fallback=True, beta=[api_error(anthropic.BadRequestError, 400, "messages: invalid")])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == "bad_request"
    assert p._client.messages.calls == [] and not p._fallback_rejected


def test_fallback_blocks_trimmed_before_boundary_and_dropped_without_beta(provider):
    raw = [{"type": "thinking", "thinking": "x", "signature": "s"},
           {"type": "tool_use", "id": "old", "name": "x", "input": {}},
           {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}},
           {"type": "text", "text": "after"}]
    msgs = [Message(role="user", text="q"),
            Message(role="assistant", raw=raw, raw_provider="claude"),
            Message(role="tool", tool_results=[ToolResult("old", "x", "stale")]),
            Message(role="user", text="next")]
    p = provider(fallback=True, beta=[TEXT])
    chat(p, msgs)
    sent = p._client.beta.messages.calls[0]["messages"]
    assert [b["type"] for b in sent[1]["content"]] == ["fallback", "text"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    off = provider(fallback=False, plain=[TEXT])
    chat(off, msgs)
    assert [b["type"] for b in off._client.messages.calls[0]["messages"][1]["content"]] == ["text"]


@pytest.mark.parametrize("cls,status,kind,retryable", [
    (anthropic.AuthenticationError, 401, "auth", False),
    (anthropic.PermissionDeniedError, 403, "auth", False),
    (anthropic.RateLimitError, 429, "rate_limit", True),
    (anthropic.InternalServerError, 500, "unavailable", True),
    (anthropic.OverloadedError, 529, "unavailable", True),
    (anthropic.ServiceUnavailableError, 503, "unavailable", True),
    (anthropic.NotFoundError, 404, "not_found", False),
    (anthropic.BadRequestError, 400, "bad_request", False),
])
def test_error_classification(provider, cls, status, kind, retryable):
    p = provider(plain=[api_error(cls, status)])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == kind and ei.value.retryable is retryable
    assert ei.value.status == status


def test_timeout_and_connection(provider):
    req = httpx2.Request("POST", "http://test")
    p = provider(plain=[anthropic.APITimeoutError(request=req), anthropic.APIConnectionError(request=req)])
    with pytest.raises(ProviderError) as t:
        chat(p)
    assert t.value.kind == "timeout" and t.value.retryable
    with pytest.raises(ProviderError) as c:
        chat(p)
    assert c.value.kind == "unavailable" and c.value.retryable


def test_error_message_redacted_and_truncated(provider):
    p = provider(plain=[api_error(anthropic.AuthenticationError, 401, f"bad key {KEY} " + "x" * 500)])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert KEY not in str(ei.value) and "***" in str(ei.value) and len(str(ei.value)) <= 300
    assert ei.value.__cause__ is None


def test_missing_key(make_config):
    p = ClaudeProvider(make_config())
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == "auth" and "ANTHROPIC_API_KEY" in str(ei.value)


def test_client_built_without_sdk_retries(make_config, monkeypatch):
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update(kw) or object())
    ClaudeProvider(make_config({"providers": {"claude": {"api_key": KEY}}}))._get_client()
    assert seen["max_retries"] == 0 and seen["timeout"] >= 60 and seen["api_key"] == KEY


def test_empty_response_and_truncated_tool(provider):
    p = provider(plain=[make_response([]),
                        make_response([ToolUseBlock(type="tool_use", id="t", name="x", input={})], "max_tokens")])
    with pytest.raises(ProviderError):
        chat(p)
    with pytest.raises(ProviderError):
        chat(p)


def test_capabilities_and_models(provider):
    p = provider()
    assert p.supports_vision("m") and not p.supports_audio("m")
    assert p.list_models() == ["claude-a", "claude-b"]
