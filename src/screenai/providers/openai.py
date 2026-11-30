from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any

from ..config import Config
from ..errors import ProviderError, billing_error, kind_from_status
from .base import Effort, Message, ToolCall, ToolSpec, Turn

TIMEOUT_S = 120.0
_VALID_ID = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")
_REASONING_PREFIXES = ("o1", "o3", "o4", "gpt-5")
_AUDIO_EXT = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3", "audio/mp3": "mp3",
              "audio/ogg": "ogg", "audio/webm": "webm", "audio/flac": "flac", "audio/mp4": "m4a"}


def sanitize_id(raw_id: str) -> str:
    """OpenAI caps tool-call ids at 40 chars of [a-zA-Z0-9_-]; other providers' ids are hashed if they differ."""
    if _VALID_ID.match(raw_id or ""):
        return raw_id
    return "call_" + hashlib.sha1((raw_id or "").encode()).hexdigest()[:16]


class OpenAIProvider:
    name = "openai"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._client = None
        self._no_reasoning: set[str] = set()

    @property
    def base_url(self) -> str:
        return (self.config.get("providers.openai.base_url", "") or "").strip()

    def _get_client(self):
        if self._client is None:
            import openai

            key = self.config.api_key("openai")
            if not key and not self.base_url:
                raise ProviderError("auth", "falta la API key de OpenAI (screenai provider key openai "
                                    "o OPENAI_API_KEY)", provider=self.name)
            self._client = openai.OpenAI(api_key=key or "not-needed", base_url=self.base_url or None,
                                         timeout=TIMEOUT_S, max_retries=0)
        return self._client

    # ── conversion ───────────────────────────────────────────────────────────
    @staticmethod
    def _messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            if m.role == "user":
                if m.images:
                    parts: list[dict[str, Any]] = []
                    if m.text:
                        parts.append({"type": "text", "text": m.text})
                    for i in m.images:
                        url = f"data:{i.mime};base64,{base64.b64encode(i.data).decode('ascii')}"
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": m.text})
            elif m.role == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {"id": sanitize_id(c.id), "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                        for c in m.tool_calls]
                elif not m.text:
                    continue
                out.append(msg)
            elif m.role == "tool":
                for r in m.tool_results:
                    content = f"Error: {r.content}" if r.is_error else r.content
                    out.append({"role": "tool", "tool_call_id": sanitize_id(r.call_id), "content": content})
        return out

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
        return [{"type": "function",
                 "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools]

    # ── API ──────────────────────────────────────────────────────────────────
    def _accepts_reasoning(self, model: str) -> bool:
        return (not self.base_url and model not in self._no_reasoning
                and model.lower().startswith(_REASONING_PREFIXES))

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: Effort = "low") -> Turn:
        client = self._get_client()
        kwargs: dict[str, Any] = {"model": model, "messages": self._messages(system, messages)}
        if tools:
            kwargs["tools"] = self._tools(tools)
        use_effort = self._accepts_reasoning(model)
        if use_effort:
            kwargs["reasoning_effort"] = effort
        try:
            try:
                resp = client.chat.completions.create(**kwargs)
            except Exception as e:
                if not (use_effort and self._is_reasoning_rejection(e)):
                    raise
                self._no_reasoning.add(model)
                kwargs.pop("reasoning_effort")
                resp = client.chat.completions.create(**kwargs)
        except Exception as e:  # noqa: BLE001 - classified; raw SDK errors may echo request data
            raise self._classify(e, model) from None
        return self._parse(resp, model)

    @staticmethod
    def _is_reasoning_rejection(e: Exception) -> bool:
        import openai

        return isinstance(e, openai.BadRequestError) and "reasoning" in str(e).lower()

    def _parse(self, resp: Any, model: str) -> Turn:
        choice = (getattr(resp, "choices", None) or [None])[0]
        message = getattr(choice, "message", None)
        if message is None:
            raise ProviderError("bad_request", "OpenAI no devolvió respuesta", provider=self.name, model=model)
        if getattr(choice, "finish_reason", None) == "content_filter":
            raise ProviderError("bad_request", "OpenAI filtró la respuesta (content_filter)",
                                provider=self.name, model=model)
        calls: list[ToolCall] = []
        for i, tc in enumerate(getattr(message, "tool_calls", None) or []):
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            calls.append(ToolCall(id=tc.id or f"call_{i}", name=fn.name, arguments=self._arguments(fn, model)))
        text = (message.content or "").strip()
        if not text and not calls:
            raise ProviderError("bad_request", "OpenAI devolvió una respuesta vacía",
                                provider=self.name, model=model)
        return Turn(text=text, tool_calls=calls, raw=None, model=getattr(resp, "model", "") or model)

    def _arguments(self, fn: Any, model: str) -> dict[str, Any]:
        raw = (fn.arguments or "").strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            raise ProviderError("bad_request", f"argumentos de herramienta inválidos para {fn.name!r}",
                                provider=self.name, model=model)
        return parsed

    def _classify(self, e: Exception, model: str) -> ProviderError:
        import openai

        if isinstance(e, ProviderError):
            return e
        msg = self.config.redact(str(getattr(e, "message", "") or e))[:300]
        status = getattr(e, "status_code", None)
        billing = billing_error(str(e), provider=self.name, model=model, status=status)
        if billing:
            return billing

        def err(kind: Any, text: str = msg) -> ProviderError:
            return ProviderError(kind, text, provider=self.name, model=model, status=status)

        if isinstance(e, openai.APITimeoutError):
            return err("timeout", "tiempo de espera agotado")
        if isinstance(e, openai.APIConnectionError):
            where = self.base_url or "OpenAI"
            return err("unavailable", f"sin conexión con {self.config.redact(where)}")
        if isinstance(e, openai.AuthenticationError | openai.PermissionDeniedError):
            return err("auth")
        if isinstance(e, openai.RateLimitError):
            return err("rate_limit")
        if isinstance(e, openai.NotFoundError):
            return err("not_found")
        if isinstance(e, openai.BadRequestError | openai.UnprocessableEntityError):
            return err("bad_request")
        if isinstance(e, openai.InternalServerError):
            return err("timeout" if status in (408, 504) else "unavailable")
        if isinstance(e, openai.APIStatusError):
            kind = kind_from_status(status, msg)
            return err("bad_request" if kind == "unknown" else kind)
        return err("unknown")

    def supports_audio(self, model: str) -> bool:
        return False

    def supports_vision(self, model: str) -> bool:
        return True

    def list_models(self) -> list[str]:
        client = self._get_client()
        try:
            return sorted(m.id for m in client.models.list())
        except Exception as e:  # noqa: BLE001 - classified by _classify
            raise self._classify(e, "") from None

    def transcribe(self, audio: bytes, mime: str, model: str) -> str:
        client = self._get_client()
        ext = _AUDIO_EXT.get(mime.lower(), "wav")
        try:
            resp = client.audio.transcriptions.create(model=model, file=(f"audio.{ext}", audio, mime),
                                                      language="es")
        except Exception as e:  # noqa: BLE001 - classified by _classify
            raise self._classify(e, model) from None
        return (getattr(resp, "text", "") or "").strip()
