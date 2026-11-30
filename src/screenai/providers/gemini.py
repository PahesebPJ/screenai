from __future__ import annotations

from typing import Any

from ..config import Config
from ..errors import ProviderError, billing_error, kind_from_status
from .base import Effort, Message, ToolCall, ToolSpec, Turn

TIMEOUT_MS = 90_000
FOREIGN_THOUGHT_SIGNATURE = b"skip_thought_signature_validator"


class GeminiProvider:
    name = "gemini"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google import genai
            from google.genai import types

            key = self.config.api_key("gemini")
            if not key:
                raise ProviderError("auth", "falta la API key de Gemini (providers.gemini.api_key)",
                                    provider=self.name)
            self._client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(
                    timeout=TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1)),
            )
        return self._client

    # ── conversion ───────────────────────────────────────────────────────────
    @staticmethod
    def _contents(messages: list[Message]) -> list[Any]:
        from google.genai import types

        out: list[Any] = []
        for m in messages:
            if m.role == "user":
                parts = [types.Part.from_bytes(data=i.data, mime_type=i.mime) for i in m.images]
                parts += [types.Part.from_bytes(data=a.data, mime_type=a.mime) for a in m.audio]
                if m.text:
                    parts.append(types.Part.from_text(text=m.text))
                out.append(types.Content(role="user", parts=parts))
            elif m.role == "assistant":
                if m.raw_provider == "gemini" and m.raw is not None:
                    out.append(m.raw)
                    continue
                parts = []
                if m.text:
                    parts.append(types.Part.from_text(text=m.text))
                for c in m.tool_calls:
                    # Calls made by another provider carry no Gemini thought signature; Gemini 3 rejects
                    # unsigned function calls in history unless this documented placeholder is sent.
                    parts.append(types.Part(
                        function_call=types.FunctionCall(id=c.id, name=c.name, args=c.arguments),
                        thought_signature=FOREIGN_THOUGHT_SIGNATURE))
                out.append(types.Content(role="model", parts=parts))
            elif m.role == "tool":
                parts = []
                for r in m.tool_results:
                    payload = {"error": r.content} if r.is_error else {"result": r.content}
                    part = types.Part.from_function_response(name=r.name, response=payload)
                    if part.function_response is not None and r.call_id and not r.call_id.startswith("gem-"):
                        part.function_response.id = r.call_id
                    parts.append(part)
                out.append(types.Content(role="user", parts=parts))
        return out

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[Any]:
        from google.genai import types

        if not tools:
            return []
        decls = [types.FunctionDeclaration(name=t.name, description=t.description,
                                           parameters_json_schema=t.parameters) for t in tools]
        return [types.Tool(function_declarations=decls)]

    # ── API ──────────────────────────────────────────────────────────────────
    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: Effort = "low") -> Turn:
        from google.genai import types

        client = self._get_client()
        cfg = types.GenerateContentConfig(
            system_instruction=system or None,
            tools=self._tools(tools) or None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        try:
            resp = client.models.generate_content(model=model, contents=self._contents(messages), config=cfg)
        except Exception as e:  # noqa: BLE001 - classified; raw SDK errors may echo request data
            raise self._classify(e, model) from None

        cand = (resp.candidates or [None])[0]
        content = getattr(cand, "content", None)
        texts: list[str] = []
        calls: list[ToolCall] = []
        for i, part in enumerate(getattr(content, "parts", None) or []):
            if getattr(part, "thought", False):
                continue
            if part.function_call is not None:
                fc = part.function_call
                calls.append(ToolCall(id=fc.id or f"gem-{i}", name=fc.name or "", arguments=dict(fc.args or {})))
            elif part.text:
                texts.append(part.text)
        if not texts and not calls:
            reason = getattr(cand, "finish_reason", None)
            raise ProviderError("bad_request", f"Gemini no devolvió respuesta (finish_reason={reason})",
                                provider=self.name, model=model)
        return Turn(text="".join(texts).strip(), tool_calls=calls, raw=content, model=model)

    def _classify(self, e: Exception, model: str) -> ProviderError:
        from google.genai import errors as gerrors

        if isinstance(e, ProviderError):
            return e
        if isinstance(e, gerrors.APIError):
            billing = billing_error(str(e), provider=self.name, model=model, status=getattr(e, "code", None))
            if billing:
                return billing
            msg = self.config.redact(str(getattr(e, "message", "") or e))[:300]
            kind = kind_from_status(getattr(e, "code", None), msg)
            if kind == "unknown":
                kind = "bad_request"
            return ProviderError(kind, msg, provider=self.name, model=model, status=getattr(e, "code", None))
        name = type(e).__name__.lower()
        if "timeout" in name:
            return ProviderError("timeout", "tiempo de espera agotado", provider=self.name, model=model)
        if "connect" in name or "network" in name:
            return ProviderError("unavailable", "sin conexión con Gemini", provider=self.name, model=model)
        return ProviderError("unknown", self.config.redact(str(e))[:300], provider=self.name, model=model)

    def supports_audio(self, model: str) -> bool:
        return True

    def supports_vision(self, model: str) -> bool:
        return True

    def list_models(self) -> list[str]:
        client = self._get_client()
        try:
            models = list(client.models.list())
        except Exception as e:  # noqa: BLE001 - classified by _classify
            raise self._classify(e, "") from None
        names = []
        for m in models:
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            names.append((m.name or "").removeprefix("models/"))
        return sorted(n for n in names if n)

    def transcribe(self, audio: bytes, mime: str, model: str) -> str:
        """Used by stt.py when another provider is active and stt.engine resolves to gemini."""
        from google.genai import types

        client = self._get_client()
        try:
            resp = client.models.generate_content(model=model, contents=[types.Content(role="user", parts=[
                types.Part.from_bytes(data=audio, mime_type=mime),
                types.Part.from_text(text="Transcribe literalmente este audio en su idioma original. "
                                          "Devuelve solo la transcripción."),
            ])])
        except Exception as e:  # noqa: BLE001 - classified by _classify
            raise self._classify(e, model) from None
        return (resp.text or "").strip()
