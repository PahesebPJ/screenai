from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

from ..config import Config
from ..errors import ProviderError, billing_error, kind_from_status
from .base import Effort, Message, ToolCall, ToolSpec, Turn

TIMEOUT_S = 120.0
MAX_TOKENS = 16_000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
_VALID_ID = re.compile(r"^[a-zA-Z0-9_-]+$")


def sanitize_id(raw_id: str) -> str:
    """Tool-use ids must match ^[a-zA-Z0-9_-]+$; ids from other providers are hashed when they don't."""
    if raw_id and _VALID_ID.match(raw_id):
        return raw_id
    return "call_" + hashlib.sha1(raw_id.encode()).hexdigest()[:16]


def _block_param(block: Any) -> dict[str, Any]:
    if isinstance(block, dict):
        return block
    return block.model_dump(mode="json", by_alias=True, exclude_none=True)


def _replay_blocks(raw: list[Any], *, fallback_enabled: bool) -> tuple[list[dict[str, Any]], set[str]]:
    """Return the native blocks to echo plus ids of tool_use blocks that must be omitted.

    After a server-side fallback, thinking/tool_use blocks before the last `fallback` block must not
    be echoed (the fallback block itself stays in place); without the beta, fallback blocks are dropped.
    """
    params = [_block_param(b) for b in raw]
    boundary = max((i for i, b in enumerate(params) if b.get("type") == "fallback"), default=-1)
    out: list[dict[str, Any]] = []
    dropped: set[str] = set()
    for i, b in enumerate(params):
        kind = b.get("type")
        if kind == "fallback":
            if fallback_enabled:
                out.append(b)
        elif i < boundary and kind in ("thinking", "redacted_thinking", "tool_use"):
            if kind == "tool_use":
                dropped.add(str(b.get("id", "")))
        else:
            out.append(b)
    return out, dropped


class ClaudeProvider:
    name = "claude"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._client = None
        self._fallback_rejected = False

    def _get_client(self):
        if self._client is None:
            import anthropic

            key = self.config.api_key("claude")
            if not key:
                raise ProviderError(
                    "auth", "falta la API key de Claude (screenai provider key claude o ANTHROPIC_API_KEY)",
                    provider=self.name)
            self._client = anthropic.Anthropic(api_key=key, timeout=TIMEOUT_S, max_retries=0)
        return self._client

    def _fallback_enabled(self) -> bool:
        return bool(self.config.get("providers.claude.refusal_fallback", True)) and not self._fallback_rejected

    # ── conversion ───────────────────────────────────────────────────────────
    def _convert(self, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        # raw id -> new ids in call order; results (same order as calls) consume them one by one.
        id_map: dict[str, list[str]] = {}
        dropped: set[str] = set()
        last_is_tool_results = False

        def unique(raw_id: str) -> str:
            base = sanitize_id(raw_id)
            candidate, n = base, 1
            while candidate in used_ids:
                n += 1
                candidate = f"{base}_{n}"
            used_ids.add(candidate)
            return candidate

        for m in messages:
            if m.role == "user":
                blocks: list[dict[str, Any]] = [
                    {"type": "image", "source": {"type": "base64", "media_type": i.mime,
                                                 "data": base64.b64encode(i.data).decode("ascii")}}
                    for i in m.images]
                if m.text:
                    blocks.append({"type": "text", "text": m.text})
                if not blocks:
                    continue
                if last_is_tool_results:
                    out[-1]["content"].extend(blocks)
                else:
                    out.append({"role": "user", "content": blocks})
                last_is_tool_results = False
            elif m.role == "assistant":
                last_is_tool_results = False
                id_map = {}
                dropped = set()
                if m.raw_provider == "claude" and isinstance(m.raw, list) and m.raw:
                    blocks, dropped = _replay_blocks(m.raw, fallback_enabled=self._fallback_enabled())
                    for b in blocks:
                        if b.get("type") == "tool_use":
                            used_ids.add(str(b["id"]))
                            id_map.setdefault(str(b["id"]), []).append(str(b["id"]))
                else:
                    blocks = []
                    if m.text:
                        blocks.append({"type": "text", "text": m.text})
                    for c in m.tool_calls:
                        new_id = unique(c.id)
                        id_map.setdefault(c.id, []).append(new_id)
                        blocks.append({"type": "tool_use", "id": new_id, "name": c.name, "input": c.arguments})
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
            elif m.role == "tool":
                results = []
                for r in m.tool_results:
                    if r.call_id in dropped:
                        continue
                    queue = id_map.get(r.call_id) or []
                    tool_use_id = queue.pop(0) if queue else sanitize_id(r.call_id)
                    results.append({"type": "tool_result", "tool_use_id": tool_use_id,
                                    "content": r.content, "is_error": r.is_error})
                if not results:
                    continue
                if last_is_tool_results:
                    out[-1]["content"][:0] = results
                else:
                    out.append({"role": "user", "content": results})
                last_is_tool_results = True
        return out

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools]

    # ── API ──────────────────────────────────────────────────────────────────
    def _create(self, client: Any, kwargs: dict[str, Any]) -> Any:
        if not self._fallback_enabled():
            return client.messages.create(**kwargs)
        try:
            return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        except Exception as e:
            if not self._is_fallback_rejection(e):
                raise
            self._fallback_rejected = True
            kwargs["messages"] = self._strip_fallback_blocks(kwargs["messages"])
            return client.messages.create(**kwargs)

    @staticmethod
    def _is_fallback_rejection(e: Exception) -> bool:
        import anthropic

        if not isinstance(e, anthropic.BadRequestError | anthropic.UnprocessableEntityError):
            return False
        low = str(e).lower()
        return "fallback" in low or "anthropic-beta" in low

    @staticmethod
    def _strip_fallback_blocks(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for m in messages:
            content = m["content"]
            if m["role"] == "assistant" and isinstance(content, list):
                content = [b for b in content if b.get("type") != "fallback"]
                if not content:
                    continue
            out.append({**m, "content": content})
        return out

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: Effort = "low") -> Turn:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "messages": self._convert(messages),
            "output_config": {"effort": effort},
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = self._tools(tools)
        try:
            resp = self._create(client, kwargs)
        except Exception as e:  # noqa: BLE001 - classified; raw SDK errors may echo request data
            raise self._classify(e, model) from None
        return self._parse(resp, model)

    def _parse(self, resp: Any, model: str) -> Turn:
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None) or "sin categoría"
            raise ProviderError("bad_request", f"Claude rechazó la petición ({category})",
                                provider=self.name, model=model)
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in resp.content or []:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {}
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(args)))
        if calls and resp.stop_reason == "max_tokens":
            raise ProviderError("bad_request", "Claude cortó la respuesta (max_tokens) en mitad de una herramienta",
                                provider=self.name, model=model)
        if not texts and not calls:
            raise ProviderError("bad_request", f"Claude no devolvió respuesta (stop_reason={resp.stop_reason})",
                                provider=self.name, model=model)
        return Turn(text="".join(texts).strip(), tool_calls=calls, raw=list(resp.content),
                    model=getattr(resp, "model", "") or model)

    def _classify(self, e: Exception, model: str) -> ProviderError:
        import anthropic

        if isinstance(e, ProviderError):
            return e
        msg = self.config.redact(str(getattr(e, "message", "") or e))[:300]
        status = getattr(e, "status_code", None)
        billing = billing_error(str(e), provider=self.name, model=model, status=status)
        if billing:
            return billing

        def err(kind: Any, text: str = msg) -> ProviderError:
            return ProviderError(kind, text, provider=self.name, model=model, status=status)

        if isinstance(e, anthropic.APITimeoutError):
            return err("timeout", "tiempo de espera agotado")
        if isinstance(e, anthropic.APIConnectionError):
            return err("unavailable", "sin conexión con Claude")
        if isinstance(e, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
            return err("auth")
        if isinstance(e, anthropic.EnforcedSpendLimitReachedError):
            return err("billing")
        if isinstance(e, anthropic.RateLimitError):
            return err("rate_limit")
        if isinstance(e, anthropic.NotFoundError):
            return err("not_found")
        if isinstance(e, anthropic.BadRequestError):
            return err("bad_request")
        if isinstance(e, anthropic.GatewayTimeoutError | anthropic.DeadlineExceededError
                      | anthropic.RequestTimeoutError):
            return err("timeout")
        if isinstance(e, anthropic.InternalServerError):
            return err("unavailable")
        if isinstance(e, anthropic.APIStatusError):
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
