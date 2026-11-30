from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.request

import pytest

from screenai.errors import ProviderError
from screenai.providers.base import Media, Message, ToolCall, ToolResult, ToolSpec
from screenai.providers.ollama import OllamaProvider, strip_think

CAPS = {"qwen3:8b": ["completion", "tools", "thinking"], "gemma3:4b": ["completion", "vision"]}
SPEC = ToolSpec("capture_screen", "Capture", {"type": "object", "properties": {}})


class FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOllama:
    """Routes urlopen by path; `chat` outcomes are consumed in order."""

    def __init__(self, chat_outcomes=()):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.chat_outcomes = list(chat_outcomes)

    def __call__(self, req, timeout=None):
        path = req.full_url.split("11434", 1)[-1]
        body = json.loads(req.data) if req.data else None
        self.requests.append((req.get_method(), path, body))
        if path == "/api/show":
            model = body["model"]
            if model not in CAPS:
                raise self.http_error(req.full_url, 404, f"model '{model}' not found")
            return FakeResponse({"capabilities": CAPS[model]})
        if path == "/api/tags":
            return FakeResponse({"models": [{"name": "b:1"}, {"name": "a:1"}]})
        out = self.chat_outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return FakeResponse(out)

    @staticmethod
    def http_error(url, code, message):
        return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(json.dumps({"error": message}).encode()))

    def chat_bodies(self):
        return [b for _, p, b in self.requests if p == "/api/chat"]


@pytest.fixture
def ollama(make_config, monkeypatch):
    def _make(chat_outcomes=(), raw=None):
        fake = FakeOllama(chat_outcomes)
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        return OllamaProvider(make_config(raw)), fake
    return _make


def reply(content="", tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"message": message, "done": True, "done_reason": "stop"}


def chat(p, model="qwen3:8b", messages=None, tools=(), effort="medium"):
    return p.chat(model=model, system="sys", messages=messages or [Message(role="user", text="hi")],
                  tools=list(tools), effort=effort)


def test_basic_chat_payload(ollama):
    p, fake = ollama([reply("Hola")])
    turn = chat(p, tools=[SPEC])
    body = fake.chat_bodies()[0]
    assert body["stream"] is False and body["keep_alive"] == "5m" and body["model"] == "qwen3:8b"
    assert body["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert body["tools"][0]["function"]["name"] == "capture_screen"
    assert "think" not in body
    assert turn.text == "Hola" and turn.raw is None and turn.model == "qwen3:8b"


def test_think_disabled_only_for_low_effort_on_thinking_models(ollama):
    p, fake = ollama([reply("a"), reply("b"), reply("c")])
    chat(p, effort="low")
    chat(p, effort="high")
    chat(p, model="gemma3:4b", effort="low")
    bodies = fake.chat_bodies()
    assert bodies[0]["think"] is False
    assert "think" not in bodies[1] and "think" not in bodies[2]


def test_numeric_keep_alive_becomes_int(ollama):
    p, fake = ollama([reply("a")], {"providers": {"ollama": {"keep_alive": "-1"}}})
    chat(p)
    assert fake.chat_bodies()[0]["keep_alive"] == -1


def test_think_blocks_stripped():
    assert strip_think("<think>\nplan\n</think>\nHola") == "Hola"


def test_think_blocks_stripped_in_chat(ollama):
    p, _ = ollama([reply("<think>x</think>Hola")])
    assert chat(p).text == "Hola"


def test_tool_calls_get_generated_ids(ollama):
    calls = [{"function": {"name": "capture_screen", "arguments": {"a": 1}}},
             {"function": {"name": "other", "arguments": '{"b": 2}'}}]
    p, _ = ollama([reply("", calls), reply("", calls[:1])])
    turn = chat(p, tools=[SPEC])
    assert turn.tool_calls == [ToolCall("ollama-1", "capture_screen", {"a": 1}),
                               ToolCall("ollama-2", "other", {"b": 2})]
    assert chat(p, tools=[SPEC]).tool_calls[0].id == "ollama-3"


def test_conversion_round_trip_with_images(ollama):
    p, fake = ollama([reply("listo")])
    msgs = [
        Message(role="user", text="mira", images=[Media(b"img", "image/png")]),
        Message(role="assistant", text="voy", tool_calls=[ToolCall("ollama-1", "capture_screen", {"x": 1})],
                raw="ignored", raw_provider="claude"),
        Message(role="tool", tool_results=[ToolResult("ollama-1", "capture_screen", "ok"),
                                           ToolResult("ollama-2", "other", "mal", is_error=True)]),
    ]
    chat(p, messages=msgs, tools=[SPEC])
    sent = fake.chat_bodies()[0]["messages"]
    assert sent[1] == {"role": "user", "content": "mira", "images": [base64.b64encode(b"img").decode()]}
    assert sent[2] == {"role": "assistant", "content": "voy",
                       "tool_calls": [{"function": {"name": "capture_screen", "arguments": {"x": 1}}}]}
    assert sent[3] == {"role": "tool", "tool_name": "capture_screen", "content": "ok"}
    assert sent[4] == {"role": "tool", "tool_name": "other", "content": "Error: mal"}


def test_capabilities_drive_vision_and_are_cached(ollama):
    p, fake = ollama()
    assert p.supports_vision("gemma3:4b") is True
    assert p.supports_vision("qwen3:8b") is False
    assert p.supports_vision("gemma3:4b") is True
    assert p.supports_vision("missing") is False
    assert sum(1 for _, path, _ in fake.requests if path == "/api/show") == 3
    assert p.supports_audio("qwen3:8b") is False


def test_model_without_tools_called_without_tools_and_warns_once(ollama, caplog):
    p, fake = ollama([reply("a"), reply("b")])
    with caplog.at_level("WARNING"):
        chat(p, model="gemma3:4b", tools=[SPEC])
        chat(p, model="gemma3:4b", tools=[SPEC])
    assert all("tools" not in b for b in fake.chat_bodies())
    assert sum("no tool support" in r.message for r in caplog.records) == 1


def test_connection_refused_maps_to_unavailable(ollama, monkeypatch):
    p, _ = ollama()

    def refuse(req, timeout=None):
        raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == "unavailable" and ei.value.retryable
    assert "Ollama no responde en http://localhost:11434" in str(ei.value) and "ollama serve" in str(ei.value)


def test_timeout_maps_to_timeout(ollama):
    p, _ = ollama([TimeoutError("timed out"), urllib.error.URLError(TimeoutError("t"))])
    for _ in range(2):
        with pytest.raises(ProviderError) as ei:
            chat(p)
        assert ei.value.kind == "timeout" and ei.value.retryable


def test_unknown_model_is_not_found_with_pull_hint(ollama):
    p, _ = ollama()
    with pytest.raises(ProviderError) as ei:
        chat(p, model="nope")
    assert ei.value.kind == "not_found" and "ollama pull nope" in str(ei.value) and not ei.value.retryable


def test_http_status_mapping(ollama):
    err = FakeOllama.http_error
    p, _ = ollama([err("http://localhost:11434/api/chat", 400, "bad payload"),
                   err("http://localhost:11434/api/chat", 500, "crash"),
                   err("http://localhost:11434/api/chat", 404, "model 'qwen3:8b' not found")])
    with pytest.raises(ProviderError) as e400:
        chat(p)
    assert e400.value.kind == "bad_request" and str(e400.value) == "bad payload"
    with pytest.raises(ProviderError) as e500:
        chat(p)
    assert e500.value.kind == "unavailable"
    with pytest.raises(ProviderError) as e404:
        chat(p)
    assert e404.value.kind == "not_found"


def test_empty_reply_and_invalid_tool_arguments(ollama):
    p, _ = ollama([reply(""), reply("", [{"function": {"name": "x", "arguments": "{oops"}}])])
    with pytest.raises(ProviderError):
        chat(p)
    with pytest.raises(ProviderError):
        chat(p, tools=[SPEC])


@pytest.mark.parametrize("host", ["ftp://localhost:11434", "localhost:11434", "file:///etc/passwd"])
def test_host_scheme_validated(ollama, host):
    p, _ = ollama(raw={"providers": {"ollama": {"host": host}}})
    with pytest.raises(ProviderError) as ei:
        chat(p)
    assert ei.value.kind == "config"


def test_custom_host_used_and_list_models(ollama, monkeypatch):
    p, fake = ollama(raw={"providers": {"ollama": {"host": "http://gpu-box:11434/"}}})
    seen = []
    original = urllib.request.urlopen

    def spy(req, timeout=None):
        seen.append(req.full_url)
        return original(req, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", spy)
    assert p.list_models() == ["a:1", "b:1"]
    assert seen == ["http://gpu-box:11434/api/tags"]
    assert fake.requests[0][0] == "GET"
