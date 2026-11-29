from __future__ import annotations

import json
from types import SimpleNamespace

import httpx2
import openai
import pytest

from screenai.errors import ProviderError
from screenai.providers.base import Media, Message, ToolCall, ToolResult, ToolSpec
from screenai.providers.openai import OpenAIProvider, sanitize_id

KEY = "sk-openai-secret-123456"


def api_error(cls, status: int, message: str = "boom"):
    req = httpx2.Request("POST", "http://test")
    return cls(message, response=httpx2.Response(status, request=req), body=None)


def completion(content=None, tool_calls=None, finish="stop"):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(model="gpt-test", choices=[SimpleNamespace(message=msg, finish_reason=finish)])


def tool_call(call_id, name, arguments):
    return SimpleNamespace(id=call_id, type="function", function=SimpleNamespace(name=name, arguments=arguments))


class FakeClient:
    def __init__(self, outcomes=(), transcription="  hola  "):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

        def create(**kwargs):
            self.calls.append(kwargs)
            out = self.outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

        def transcribe(**kwargs):
            self.transcribe_kwargs = kwargs
            return SimpleNamespace(text=transcription)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=transcribe))
        self.models = SimpleNamespace(list=lambda: [SimpleNamespace(id="m-b"), SimpleNamespace(id="m-a")])


@pytest.fixture
def provider(make_config):
    def _make(outcomes=(), base_url: str = "", **client_kw):
        cfg = make_config({"providers": {"openai": {"api_key": KEY, "base_url": base_url}}})
        p = OpenAIProvider(cfg)
        p._client = FakeClient(outcomes, **client_kw)
        return p
    return _make


SPEC = ToolSpec("capture_screen", "Capture", {"type": "object", "properties": {}})


def chat(p, messages=None, model="gpt-4o-mini", **kw):
    return p.chat(model=model, system=kw.pop("system", "sys"),
                  messages=messages or [Message(role="user", text="hi")], tools=kw.pop("tools", []), **kw)


def test_request_shape_and_text(provider):
    p = provider([completion(" hola ")])
    turn = chat(p, tools=[SPEC])
    sent = p._client.calls[0]
    assert sent["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert sent["tools"] == [{"type": "function", "function": {
        "name": "capture_screen", "description": "Capture", "parameters": {"type": "object", "properties": {}}}}]
    assert "reasoning_effort" not in sent and "tool_choice" not in sent
    assert turn.text == "hola" and turn.model == "gpt-test"


def test_tool_round_trip_and_separate_image_message(provider):
    p = provider([completion("ok")])
    img = Media(data=b"abc", mime="image/jpeg")
    msgs = [
        Message(role="user", text="mira"),
        Message(role="assistant", tool_calls=[ToolCall("t1", "capture_screen", {"q": "ñ"}),
                                              ToolCall("t2", "other", {})], raw=["x"], raw_provider="openai"),
        Message(role="tool", tool_results=[ToolResult("t1", "capture_screen", "ok"),
                                           ToolResult("t2", "other", "fallo", is_error=True)]),
        Message(role="user", text="captura", images=[img]),
    ]
    chat(p, msgs, system="")
    sent = p._client.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "tool", "tool", "user"]
    assert sent[1]["content"] is None
    first = sent[1]["tool_calls"][0]
    assert first["id"] == "t1" and first["type"] == "function"
    assert json.loads(first["function"]["arguments"]) == {"q": "ñ"}
    assert sent[2] == {"role": "tool", "tool_call_id": "t1", "content": "ok"}
    assert sent[3]["content"] == "Error: fallo"
    parts = sent[4]["content"]
    assert parts[0] == {"type": "text", "text": "captura"}
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_tool_calls_parsed(provider):
    p = provider([completion(None, [tool_call("c1", "capture_screen", '{"a": 1}'), tool_call("c2", "x", "")])])
    turn = chat(p, tools=[SPEC])
    assert turn.tool_calls == [ToolCall("c1", "capture_screen", {"a": 1}), ToolCall("c2", "x", {})]
    assert turn.raw is None


@pytest.mark.parametrize("bad", ["{not json", "[1, 2]", '"str"'])
def test_invalid_tool_arguments_raise_bad_request(provider, bad):
    p = provider([completion(None, [tool_call("c1", "capture_screen", bad)])])
    with pytest.raises(ProviderError) as ei:
        chat(p, tools=[SPEC])
    assert ei.value.kind == "bad_request" and not ei.value.retryable


def test_sanitize_long_or_odd_ids():
    assert sanitize_id("call_abc-1") == "call_abc-1"
    long = "x" * 80
    assert len(sanitize_id(long)) <= 40 and sanitize_id(long) == sanitize_id(long)
    assert sanitize_id("a.b") != "a.b"


def test_empty_and_filtered_responses(provider):
    p = provider([completion(""), completion("x", finish="content_filter")])
    with pytest.raises(ProviderError):
        chat(p)
    with pytest.raises(ProviderError):
        chat(p)


def test_reasoning_effort_only_for_reasoning_models(provider):
    p = provider([completion("a"), completion("b")])
    chat(p, model="gpt-5", effort="high")
    chat(p, model="gpt-4o", effort="high")
    assert p._client.calls[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in p._client.calls[1]


def test_reasoning_effort_rejection_is_not_fatal_and_remembered(provider):
    rejected = api_error(openai.BadRequestError, 400, "Unrecognized request argument: reasoning_effort")
    p = provider([rejected, completion("a"), completion("b")])
    assert chat(p, model="o3-mini").text == "a"
    assert chat(p, model="o3-mini").text == "b"
    assert "reasoning_effort" in p._client.calls[0]
    assert "reasoning_effort" not in p._client.calls[1] and "reasoning_effort" not in p._client.calls[2]


def test_custom_base_url_never_sends_reasoning_effort(provider):
    p = provider([completion("a")], base_url="http://localhost:1234/v1")
    chat(p, model="gpt-5-local")
    assert "reasoning_effort" not in p._client.calls[0]


@pytest.mark.parametrize("cls,status,kind,retryable", [
    (openai.AuthenticationError, 401, "auth", False),
    (openai.PermissionDeniedError, 403, "auth", False),
    (openai.RateLimitError, 429, "rate_limit", True),
    (openai.InternalServerError, 500, "unavailable", True),
    (openai.InternalServerError, 503, "unavailable", True),
    (openai.InternalServerError, 504, "timeout", True),
    (openai.NotFoundError, 404, "not_found", False),
    (openai.BadRequestError, 400, "bad_request", False),
])
def test_error_classification(provider, cls, status, kind, retryable):
    p = provider([api_error(cls, status)])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == kind and ei.value.retryable is retryable


def test_timeout_and_connection(provider):
    req = httpx2.Request("POST", "http://test")
    p = provider([openai.APITimeoutError(request=req), openai.APIConnectionError(request=req)])
    with pytest.raises(ProviderError) as t:
        chat(p)
    assert t.value.kind == "timeout" and t.value.retryable
    with pytest.raises(ProviderError) as c:
        chat(p)
    assert c.value.kind == "unavailable" and c.value.retryable


def test_error_message_redacted(provider):
    p = provider([api_error(openai.AuthenticationError, 401, f"Incorrect API key provided: {KEY}")])
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert KEY not in str(ei.value) and "***" in str(ei.value) and ei.value.__cause__ is None


def test_key_required_unless_base_url(make_config, monkeypatch):
    with pytest.raises(ProviderError) as ei:
        chat(OpenAIProvider(make_config()))
    assert ei.value.kind == "auth"
    seen = {}
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: seen.update(kw) or object())
    OpenAIProvider(make_config({"providers": {"openai": {"base_url": "http://localhost:1234/v1"}}}))._get_client()
    assert seen["api_key"] == "not-needed" and seen["base_url"] == "http://localhost:1234/v1"
    assert seen["max_retries"] == 0


def test_transcribe_and_models(provider):
    p = provider()
    assert p.transcribe(b"RIFF", "audio/wav", "whisper-1") == "hola"
    kw = p._client.transcribe_kwargs
    assert kw["model"] == "whisper-1" and kw["language"] == "es" and kw["file"][0] == "audio.wav"
    assert p.list_models() == ["m-a", "m-b"]
    assert p.supports_vision("m") and not p.supports_audio("m")
