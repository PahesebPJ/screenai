"""Provider-neutral conversation model.

Every provider adapter converts these dataclasses to its own wire format. Conversations are short
(desktop requests), so adapters rebuild the native payload from scratch on every call; an assistant
message may carry `raw` (the provider's native content, e.g. thinking blocks or thought signatures)
which the *same* provider must replay unchanged and other providers ignore.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Role = Literal["user", "assistant", "tool"]
Effort = Literal["low", "medium", "high"]


@dataclass
class Media:
    data: bytes
    mime: str  # "image/jpeg", "image/png", "audio/wav"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class Message:
    """One conversation entry.

    - role="user": `text` plus optional `images` / `audio`.
    - role="assistant": `text` and/or `tool_calls`; `raw` + `raw_provider` for native replay.
    - role="tool": `tool_results` answering the previous assistant `tool_calls` (all of them, in one message).
    """
    role: Role
    text: str = ""
    images: list[Media] = field(default_factory=list)
    audio: list[Media] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    raw: Any = None
    raw_provider: str = ""


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object: {"type":"object","properties":...,"required":[...]}


@dataclass
class Turn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None
    model: str = ""

    def as_message(self, provider: str) -> Message:
        return Message(role="assistant", text=self.text, tool_calls=list(self.tool_calls),
                       raw=self.raw, raw_provider=provider)


@runtime_checkable
class Provider(Protocol):
    name: str

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: Effort = "low") -> Turn:
        """Run one model turn. Must raise `errors.ProviderError` (classified) on any API failure."""
        ...

    def supports_audio(self, model: str) -> bool:
        """True when `Message.audio` can be sent natively (otherwise the agent transcribes first)."""
        ...

    def supports_vision(self, model: str) -> bool:
        ...

    def list_models(self) -> list[str]:
        ...
